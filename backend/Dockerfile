FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# The migrations travel in the image of the code they belong to: the deploy runs
# `alembic upgrade head` from this image before it starts a container from it
# (CHAT-007, deploy/migrate.sh).
COPY alembic.ini .
COPY migrations ./migrations

# Set by the deploy workflow; /health reports it (see app/config.py git_sha).
ARG GIT_SHA=unknown
ENV GIT_SHA=${GIT_SHA}

EXPOSE 8000

# No --reload here: under it uvicorn runs the app in a child process, and an app
# that fails to start leaves the reloader waiting for a file change while the
# container stays up -- a bad setting would look like a deploy that worked. The
# local stack adds --reload back in docker-compose.yml.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
