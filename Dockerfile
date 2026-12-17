FROM public.ecr.aws/lambda/python:3.12-arm64

# The open-source converter, pinned for reproducible builds: https://pypi.org/project/pdf2epub3/
ARG PDF2EPUB_VERSION=1.1.0

# Install Python dependencies, including the converter with OCR support.
# RapidOCR pulls in the GUI build of OpenCV, which needs libGL (absent on Lambda);
# swap it for the headless build so OCR can load.
RUN pip install --no-cache-dir "boto3>=1.34" "stripe>=10.0" \
        "pdf2epub3[ocr]==${PDF2EPUB_VERSION}" \
 && pip uninstall -y opencv-python \
 && pip install --no-cache-dir opencv-python-headless

# Copy Lambda handlers
COPY handler.py ${LAMBDA_TASK_ROOT}/
COPY stripe_webhook.py ${LAMBDA_TASK_ROOT}/

CMD ["handler.do_convert"]
