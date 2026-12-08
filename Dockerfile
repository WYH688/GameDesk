FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    PYTHONUNBUFFERED=1 \
    XAUTHORITY=/home/gamer/.Xauthority

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium xvfb openbox x11vnc novnc websockify xclip scrot \
    fonts-liberation fonts-noto-cjk fonts-noto-color-emoji dbus-x11 \
    ca-certificates xauth \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 --shell /bin/bash gamer

WORKDIR /app
COPY driver/requirements.txt /app/driver-requirements.txt
RUN pip install --no-cache-dir -r /app/driver-requirements.txt
COPY --chown=gamer:gamer driver /app/driver
COPY --chown=gamer:gamer game_desktop/__init__.py game_desktop/schemas.py /app/game_desktop/

USER gamer
EXPOSE 8000 6080
CMD ["python", "-m", "driver.start"]
