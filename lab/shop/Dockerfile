FROM python:3.12-slim
WORKDIR /shop
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt && \
    install -d -o 10001 -g 10001 -m 755 /events && \
    install -o 10001 -g 10001 -m 644 /dev/null /events/checkout.log
COPY shop.py .
USER 10001:10001
CMD ["python", "-m", "uvicorn", "shop:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--no-proxy-headers"]
