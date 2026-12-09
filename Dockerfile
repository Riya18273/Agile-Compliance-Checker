# Agile Compliance Assistant: runs the scheduled jobs (run Mon-Fri 12:00, heartbeat 14:00) inside a container.
# Secrets (.env) and the team rules (rules/<team>.yaml) are NOT in the image: docker-compose.yml supplies them from the server.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 TZ=Asia/Kolkata
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt tzdata
COPY agent ./agent
COPY rules/team-rules.example.yaml ./rules/team-rules.example.yaml
COPY scripts/container_scheduler.py ./scripts/container_scheduler.py
RUN useradd -m app && mkdir -p runs reports && chown -R app /app
USER app
CMD ["python", "scripts/container_scheduler.py"]
