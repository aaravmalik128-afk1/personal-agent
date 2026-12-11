# personal-agent - chhota image, koi dependency nahi.
# Zero runtime deps isliye pip install nahi chahiye. Browser tool chahiye to
# neeche comment wali line kholo (image ~700 MB badi ho jaayegi).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN useradd --create-home --uid 10001 agent

WORKDIR /app
COPY --chown=agent:agent . /app

# Optional: headless browser tool
# RUN pip install playwright && playwright install --with-deps chromium

RUN mkdir -p /app/workspace && chown -R agent:agent /app/workspace

USER agent
VOLUME ["/app/workspace"]

# .env docker run --env-file se aata hai (image me secret nahi).
CMD ["python", "-m", "agent"]
