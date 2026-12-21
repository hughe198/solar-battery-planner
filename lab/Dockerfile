# The algorithm lab's image: the backend's Python dependencies only. The code itself is mounted
# from the working tree (see docker-compose.yml), so a change to the planner is tried at once,
# without a rebuild, and backend/.env is never inside the container.
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/work/backend

COPY backend/requirements.txt /tmp/requirements.txt
# tzdata: the slim image has no time zone files, and the planner works in local time.
RUN pip install --no-cache-dir -r /tmp/requirements.txt tzdata==2025.2 \
    && useradd --create-home lab

USER lab
WORKDIR /work/backend
