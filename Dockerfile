FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY softline softline
COPY softline_candidates softline_candidates
COPY data data

ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
CMD ["python", "-m", "softline", "serve", "--host", "0.0.0.0"]
