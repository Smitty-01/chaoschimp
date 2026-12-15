FROM python:3.12-slim AS build
WORKDIR /opt/flight
COPY requirements-local.txt /tmp/constraints.txt
RUN pip install --no-cache-dir --only-binary=:all: --target vendor -c /tmp/constraints.txt fastapi uvicorn sqlalchemy
COPY flight_api/*.py flight_api/
COPY infra/image/resiliencelab.service .
COPY infra/image/seed.py /tmp/seed.py
RUN python /tmp/seed.py && tar czf /tmp/flight.tar.gz vendor flight_api resiliencelab.service

FROM python:3.12-slim AS smoke
WORKDIR /opt/flight
COPY --from=build /opt/flight ./
ENV PYTHONPATH=/opt/flight/vendor FLIGHT_STORE=sandbox PYTHONDONTWRITEBYTECODE=1
USER 10001
CMD ["python","-m","uvicorn","flight_api.app:app","--host","127.0.0.1","--port","8000"]

FROM scratch AS bundle
COPY --from=build /tmp/flight.tar.gz /flight.tar.gz
