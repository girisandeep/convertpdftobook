#!/bin/bash
set -euo pipefail

# Deploy the pdf2epub service (API + landing page) using AWS SAM.
# Prerequisites: aws-cli (configured), sam-cli, Docker running.
#
# Usage (from the repository root):
#   ./deploy.sh                          # first run is guided (saves samconfig.toml)
#   ./deploy.sh --no-confirm-changeset   # subsequent deploys
#   ./deploy.sh --site-only              # just re-upload index.html (and samples/out, if built)
#
# Stripe keys live in SSM Parameter Store, not here; see README.md.

STACK_NAME="pdf2epub-service"
REGION="${AWS_DEFAULT_REGION:-${AWS_REGION:-us-east-1}}"

output() {
  aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

if [[ "${1:-}" != "--site-only" ]]; then
  echo "Building..."
  sam build --use-container

  echo "Deploying..."
  EXTRA=()
  [[ -f samconfig.toml ]] || EXTRA+=(--guided)
  sam deploy \
    --stack-name "$STACK_NAME" \
    --region "$REGION" \
    --capabilities CAPABILITY_IAM \
    --resolve-s3 \
    --resolve-image-repos \
    "${EXTRA[@]+"${EXTRA[@]}"}" \
    "$@"
fi

API_URL="$(output ApiUrl)"
SITE_URL="$(output SiteUrl)"
SITE_BUCKET="$(output SiteBucketName)"
DIST_ID="$(output SiteDistributionId)"
WEBHOOK_URL="$(output StripeWebhookUrl)"
GOOGLE_CLIENT_ID="$(output GoogleClientId)"   # empty = no Google button

echo "Publishing landing page..."
mkdir -p .aws-sam/site
sed -e "s#__API_URL__#${API_URL}#g" \
    -e "s#__GOOGLE_CLIENT_ID__#${GOOGLE_CLIENT_ID}#g" \
    -e "s#https://api.pdf2epub.com/v1#${API_URL}#g" \
    index.html > .aws-sam/site/index.html
aws s3 cp .aws-sam/site/index.html "s3://${SITE_BUCKET}/index.html" \
  --region "$REGION" --content-type "text/html; charset=utf-8" --cache-control "max-age=300"
PATHS=("/index.html" "/")

# Static pages (privacy, terms, refunds)
aws s3 sync site "s3://${SITE_BUCKET}/" --region "$REGION" --cache-control "max-age=300"
PATHS+=("/privacy/*" "/terms/*" "/refunds/*")

# Sample EPUB pages, sitemap.xml and robots.txt, built by make_samples.py
if [[ -d samples/out ]]; then
  echo "Publishing sample pages..."
  aws s3 sync samples/out "s3://${SITE_BUCKET}/" --region "$REGION" \
    --exclude "*" --include "*.epub" --content-type "application/epub+zip" --cache-control "max-age=86400"
  aws s3 sync samples/out "s3://${SITE_BUCKET}/" --region "$REGION" \
    --exclude "*.epub" --cache-control "max-age=300"
  PATHS+=("/papers/*" "/sitemap.xml" "/robots.txt")
fi
aws cloudfront create-invalidation --distribution-id "$DIST_ID" --paths "${PATHS[@]}" >/dev/null

# Tell IndexNow search engines (Bing, Yandex, ...) about every sitemap URL so changes are recrawled fast.
INDEXNOW_KEY="$(basename "$(ls site/*.txt 2>/dev/null | head -1)" .txt)"
if [[ -n "$INDEXNOW_KEY" && -f samples/out/sitemap.xml && "$SITE_URL" == https://* ]]; then
  HOST="${SITE_URL#https://}"
  python3 - "$HOST" "$INDEXNOW_KEY" samples/out/sitemap.xml <<'PY' || echo "IndexNow ping failed (not fatal)"
import json, re, sys, urllib.request
host, key, sitemap = sys.argv[1], sys.argv[2], sys.argv[3]
urls = re.findall(r"<loc>([^<]+)</loc>", open(sitemap).read())
body = json.dumps({"host": host, "key": key, "keyLocation": f"https://{host}/{key}.txt", "urlList": urls}).encode()
req = urllib.request.Request("https://api.indexnow.org/indexnow", data=body,
                             headers={"Content-Type": "application/json; charset=utf-8"})
with urllib.request.urlopen(req, timeout=20) as r:
    print(f"IndexNow: submitted {len(urls)} URLs (HTTP {r.status})")
PY
fi

echo ""
echo "=== Deployed ==="
echo "Site:            $SITE_URL"
echo "API:             $API_URL"
echo "Stripe webhook:  $WEBHOOK_URL"
