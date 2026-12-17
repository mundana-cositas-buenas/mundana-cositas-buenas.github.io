FROM jrmsdev/claude-devel:latest

LABEL maintainer="Jeremías Casteglione <jrmsdev@gmail.com>"
LABEL version="261217"

ENV MUNDANA_UPGRADE=261217

USER root:root
WORKDIR /root

ENV USER=root
ENV HOME=/root

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get clean \
	&& apt-get update -yy \
	&& apt-get dist-upgrade -yy --purge \
	&& apt-get clean \
	&& apt-get autoremove -yy --purge \
	&& rm -rf /var/lib/apt/lists/* \
		/var/cache/apt/archives/*.deb \
		/var/cache/apt/*cache.bin

ARG DEVEL_USER=devel

ENV DEVEL_USER=${DEVEL_USER}

RUN install -v -m 0750 -o ${DEVEL_USER} -g ${DEVEL_USER} -d /opt/mundana
RUN install -v -m 0750 -o ${DEVEL_USER} -g ${DEVEL_USER} -d /opt/mundana/site

USER ${DEVEL_USER}:${DEVEL_USER}
WORKDIR /home/${DEVEL_USER}

ENV USER=${DEVEL_USER}
ENV HOME=/home/${DEVEL_USER}

RUN npm version
RUN npx --version

RUN /usr/local/bin/claude --version

ENTRYPOINT ["/usr/local/bin/user-login.sh"]
