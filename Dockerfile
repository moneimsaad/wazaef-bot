FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY jobsbot jobsbot
RUN useradd --system app
USER app
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s CMD ["python", "-m", "jobsbot.health"]
CMD ["python", "-m", "jobsbot"]
