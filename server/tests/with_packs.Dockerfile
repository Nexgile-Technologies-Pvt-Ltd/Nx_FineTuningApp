# The server as a release has it when the lists of the add-on packs are signed, here with the key of `packs.py`.
# The folder of the build is the one with the lists.
ARG FROM=nx-server:dev
FROM ${FROM}
USER root
ENV LISTS=/app/lib/python3.12/site-packages/nx_engine/modules/compute/packs/lists
RUN rm -r ${LISTS}
COPY . ${LISTS}
# Training is still off in a new installation (#14).
ENV NX_ENABLE_MODULES=training
USER 10001:10001
