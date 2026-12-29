FROM python:3.12.16-alpine3.24@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# Correctifs de sécurité publiés depuis la construction de l'image de base.
RUN apk upgrade --no-cache && apk add --no-cache tzdata
WORKDIR /app
COPY requirements.txt .
RUN pip install --root-user-action=ignore -r requirements.txt && pip uninstall -y --root-user-action=ignore pip
COPY nexus_agent nexus_agent
EXPOSE 8900
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD ["wget","-q","-T","4","-O","/dev/null","http://127.0.0.1:8900/healthz"]
CMD ["python","-m","nexus_agent.app"]
