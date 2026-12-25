# A made-up next version of the server, for the tests of upgrades.
ARG FROM=nx-server:dev
FROM ${FROM}
# `works`, or `fails` for an upgrade of the database that ends with an error.
ARG STEP=works
COPY next_version.py /tmp/next_version.py
USER root
RUN python -I /tmp/next_version.py ${STEP}
USER 10001:10001
