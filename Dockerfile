FROM python:3.12-slim-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libkrb5-dev && rm -rf /var/lib/apt/lists/*
RUN python -m venv /venv
ENV PATH=/venv/bin:$PATH
COPY requirements.lock /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.lock

FROM python:3.12-slim-bookworm AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends libgssapi-krb5-2 krb5-user fonts-dejavu-core && rm -rf /var/lib/apt/lists/* \
  && useradd --uid 10001 --create-home app
COPY --from=build /venv /venv
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/mpl
COPY tools/krb5.conf /etc/krb5.conf
WORKDIR /srv
COPY tools/init.py ./tools/
COPY app ./app
COPY web ./web
# The app is another user than the one who downloaded the files, so it needs the right to read them.
RUN chmod -R a+rX /srv /etc/krb5.conf
USER app
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--no-proxy-headers", "--timeout-graceful-shutdown", "5"]

# Last on purpose: a plain "docker build ." gives the image that tools/test.sh uses.
FROM runtime AS test
USER root
# The page logic is tested with Node.js. It is not part of the app image.
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY requirements-dev.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements-dev.txt
WORKDIR /src
