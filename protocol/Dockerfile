# Lantern protocol — server + monitor + client in one stdlib-only image.
FROM python:3.12-slim
WORKDIR /app
COPY protocol/ /app/protocol/
ENV PYTHONPATH=/app/protocol \
    LANTERN_HOST=0.0.0.0 \
    LANTERN_PORT=9773 \
    LANTERN_MONITOR_PORT=9774
EXPOSE 9773 9774
# Default: run the server. Compose overrides the command for the
# monitor and client services.
CMD ["python3", "-m", "lantern.server"]
