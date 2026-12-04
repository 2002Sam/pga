FROM python:3.12-slim
RUN pip install --no-cache-dir --only-binary=:all: iroh==1.2.0 pydantic~=2.0 PyYAML~=6.0 \
    && mkdir /state && chown 10001:10001 /state
COPY src /app
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python", "-m", "pga.mesh.iroh_gateway"]
