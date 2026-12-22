FROM python:3.13-slim AS base
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app

FROM base AS test
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests tests
COPY pytest.ini .
USER 10001
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]

FROM base AS bot
USER 10001
CMD ["uvicorn", "app.hook:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header"]

FROM base AS web
USER 10001
# No access log: links in it would contain invite and reset codes.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", \
     "--no-server-header", "--proxy-headers", "--forwarded-allow-ips", "*"]
