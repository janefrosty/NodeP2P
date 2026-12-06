FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        tcpdump iproute2 net-tools ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --default-timeout=300 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple \
    --trusted-host pypi.tuna.tsinghua.edu.cn \
    -r requirements.txt

COPY src/ ./src/
COPY config/ ./config/

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

EXPOSE 8001

ENTRYPOINT ["python", "-m", "src.main"]
CMD ["--state-dir", "/app/state", "--ca-dir", "/app/ca", "--port", "8001"]