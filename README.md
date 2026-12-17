# ConvertPDFtoBook

The source code of [convertpdftobook.com](https://convertpdftobook.com): a pay-per-use service on AWS Lambda and Stripe around the
open-source [pdf2epub](https://github.com/girisandeep/pdf2epub) converter.

**Just want to convert PDFs?** You don't need this repository. Run `pip install pdf2epub3`, or use the website.

## What gets deployed

One CloudFormation stack (`pdf2epub-service`) containing:

- **HTTP API** (`/login` (also `/signup`), `/login/verify`, `/login/google`, `/me`, `/convert`, `/jobs/{id}`, `/jobs/{id}/start`, `/buy`, `/stripe/webhook`)
- **Lambdas**: small zip functions for the API plus a container-image function that runs the converter
- **S3** bucket for uploads/results (auto-expire after 1 and 7 days), **DynamoDB** tables for users and jobs
- **Landing page**: private S3 bucket + CloudFront (HTTPS); `deploy.sh` uploads `index.html` with the API URL filled in

Stripe secrets are read at runtime from SSM Parameter Store (SecureString), so they never sit in
`samconfig.toml`, CloudFormation parameters, or Lambda environment variables.

## Deploy guide

### 1. Install tools (once)

```bash
brew install awscli aws-sam-cli      # Docker Desktop must also be running
aws configure                        # access key of an IAM user/role with admin (or CFN+Lambda+S3+DynamoDB+CloudFront+IAM+ECR+SSM)
aws sts get-caller-identity          # sanity check
export AWS_DEFAULT_REGION=us-east-1  # or your preferred region
```

### 2. Put the Stripe secret key in SSM (start with TEST mode)

Stripe Dashboard -> toggle **Test mode** -> Developers -> API keys -> copy the `sk_test_...` secret key.

```bash
aws ssm put-parameter --name /pdf2epub/stripe_secret_key --type SecureString --value 'sk_test_...'
# placeholder until step 4:
aws ssm put-parameter --name /pdf2epub/stripe_webhook_secret --type SecureString --value 'unset'
```

### 3. Deploy

```bash
./deploy.sh
```

The first run is guided: accept the defaults (stack `pdf2epub-service`, leave `SiteUrl` empty,
answer **y** to "may not have authorization defined" for the public endpoints, save to `samconfig.toml`).
The converter image build takes a few minutes. At the end it prints:

```
Site:            https://dxxxx.cloudfront.net
API:             https://xxxx.execute-api.us-east-1.amazonaws.com/v1
Stripe webhook:  https://xxxx.execute-api.us-east-1.amazonaws.com/v1/stripe/webhook
```

### 4. Create the Stripe webhook

Stripe Dashboard (still Test mode) -> Developers -> **Webhooks** -> Add endpoint:

- URL: the `Stripe webhook` URL printed above
- Events: `checkout.session.completed` and `checkout.session.async_payment_succeeded`

Reveal the endpoint's **Signing secret** (`whsec_...`) and store it:

```bash
aws ssm put-parameter --name /pdf2epub/stripe_webhook_secret --type SecureString --overwrite --value 'whsec_...'
```

Lambdas cache secrets per container; to pick up a changed secret immediately, run
`./deploy.sh --no-confirm-changeset` again, or simply wait (idle containers are recycled within ~15 min).

### 5. Test end to end (test mode)

1. Open the Site URL, enter an email and open the link it sends -> you get 50 free credits.
2. Drop a small PDF -> it converts and the EPUB downloads.
3. Click **Buy credits** -> on Stripe Checkout pay with card `4242 4242 4242 4242`, any future date, any CVC.
4. You land back on the site; the balance increases within a few seconds.
5. If credits don't appear: Stripe Dashboard -> Webhooks -> your endpoint shows each delivery and its response, and
   `sam logs -n StripeWebhookFn --stack-name pdf2epub-service --tail` shows the Lambda side.

CLI alternative: `PDF2EPUB_API=<API url> python client.py signup you@example.com`, then `convert`, `buy`, `me`.

### 6. Go live

1. Complete Stripe account activation (business details, bank account for payouts).
2. Switch the Dashboard to **Live mode**, copy the `sk_live_...` key, and create the same webhook endpoint again in
   Live mode (live and test webhooks have different signing secrets).
3. Overwrite both SSM parameters with the live values, then `./deploy.sh --no-confirm-changeset`.
4. Make a real small purchase to verify, and refund it from the Dashboard if you like.

### 7. Custom domain (optional)

With the domain in Route 53, deploy **in us-east-1** (required for CloudFront certificates) and set in `samconfig.toml`:

```toml
parameter_overrides = "DomainName=example.com HostedZoneId=Z0123456789 ReportEmail=you@example.com"
```

The stack then creates the certificate, DNS records, `api.` domain and email identity for sign-in links. `ReportEmail` is optional
(weekly numbers). New SES accounts can email only verified addresses until AWS grants production access.

**Sign-in needs `DomainName`** (it is the sender of the emailed links) or Google. For "Continue with Google", create an OAuth
client of type *Web application* in Google Cloud Console, add `https://example.com/` and `https://www.example.com/` as authorized
redirect URIs, and add `GoogleClientId=...apps.googleusercontent.com` to `parameter_overrides`. The client ID is public; the
client secret isn't used.

## Updating

```bash
./deploy.sh --no-confirm-changeset   # code or infra changes
./deploy.sh --site-only              # landing page only
```

The converter is installed from PyPI at image build time. Its version is pinned by `PDF2EPUB_VERSION` in `Dockerfile`.

## Costs (rough, at low volume)

All pay-per-use: Lambda, HTTP API, DynamoDB on-demand, S3, and CloudFront are pennies per day at low traffic.
ECR stores the converter image (~$0.10/GB-month). Stripe charges its standard per-transaction fee.

## Running your own copy

The pages in `site/` and `index.html` name CloudxLab Inc as the operator and carry its policies, analytics token and brand. Replace them
with your own.

## License

AGPL-3.0-or-later (see `LICENSE`). If you run a modified version as a service, you must offer its source code to its users.
The ConvertPDFtoBook name is not covered by the license.
