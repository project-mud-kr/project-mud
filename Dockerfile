FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 mud \
    && useradd --uid 10001 --gid mud --no-create-home mud

COPY mud/*.py ./mud/
COPY mud/templates/ ./mud/templates/
COPY mud/static/ ./mud/static/
COPY configs/official_services.json ./configs/
USER mud
EXPOSE 8087
# 프록시가 알려 주는 방문자 주소는 기본으로 믿지 않는다. 믿게 하려면 FORWARDED_ALLOW_IPS를 준다(docker-compose.yml 참고).
CMD ["python", "-m", "uvicorn", "mud.web:app", "--host", "0.0.0.0", "--port", "8087", "--no-access-log", "--no-server-header", "--limit-concurrency", "100"]
