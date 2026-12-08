FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    BB_HOST=0.0.0.0 \
    BB_PORT=8504

# FFmpeg and Blender are optional runtime tools. Install them in a derived
# image or mount them in; the workbench can start without them.
WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY . /app
RUN mkdir -p /app/data /app/work /app/output

EXPOSE 8504

HEALTHCHECK --interval=30s --timeout=8s --start-period=25s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8504/login', timeout=5)"

CMD ["python", "v6/run_v6.py"]
