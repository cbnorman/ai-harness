FROM python:3.12-slim

RUN useradd --uid 65532 --create-home --shell /usr/sbin/nologin harness

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent.py secrets_proxy.py dashboard.py ./

USER 65532

ENTRYPOINT ["python", "-u"]
