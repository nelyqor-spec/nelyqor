FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN useradd --uid 10001 --create-home nelyqor
WORKDIR /app
COPY requirements.lock .
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/* \
    && pip install -r requirements.lock
COPY backend ./backend
COPY config ./config
COPY frontend ./frontend
COPY scripts ./scripts
COPY pyproject.toml .
# phase 5 : une base par volume (moteur, commandes, affichage, audit API) ; voir compose.yaml
# PATCH 15b : /graphiques (service « graphiques »), /graphiques_demandes (écrit par l'API), /demandes (lu par le service)
# PATCH 16 : /essai (moteur d'essai : bases des portefeuilles simulés et etat.json)
RUN mkdir -p /engine /commands /display /apidata /state /news /laboratoire /graphiques /graphiques_demandes /demandes /essai \
    && chown nelyqor /engine /commands /display /apidata /state /news /laboratoire /graphiques /graphiques_demandes /demandes /essai
USER nelyqor
ENV NELYQOR_DB=/engine/engine.db NELYQOR_COMMANDS_DB=/commands/commandes.db NELYQOR_DISPLAY_DB=/display/affichage.db \
    NELYQOR_API_DB=/apidata/api.db
# PATCH 17 : commit RÉELLEMENT construit (passé par scripts/mise_a_jour.sh) : la version affichée est celle qui tourne
ARG NELYQOR_COMMIT=inconnu
ENV NELYQOR_COMMIT=$NELYQOR_COMMIT
