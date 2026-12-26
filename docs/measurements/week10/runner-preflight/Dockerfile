FROM pypy:3.10-slim@sha256:5d18aa0232059c991ff8d52f1b528a6ff8f55c86154ba248a270a6eb90975f3a AS pypy_runtime
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
COPY --from=pypy_runtime /opt/pypy /opt/pypy
ENV PATH=/opt/pypy/bin:$PATH
ENV LD_LIBRARY_PATH=/opt/pypy/bin
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git util-linux libsqlite3-0 && rm -rf /var/lib/apt/lists/*
RUN pypy3 --version && pypy3 -m venv /opt/pypy-env && /opt/pypy-env/bin/python --version && unshare --version
