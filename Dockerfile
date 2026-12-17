FROM python:3.12-slim
RUN pip install --no-cache-dir "paho-mqtt>=2,<3"
WORKDIR /app
COPY lslonline.py kessel_bridge.py kessel_recorder.py kessel_web.py kessel_abbrand.py ./
EXPOSE 8080
CMD ["python", "-u", "kessel_bridge.py"]
