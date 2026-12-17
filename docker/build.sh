#!/bin/sh
set -eu

_USER=$(id -un)

exec docker build --rm \
	--build-arg "DEVEL_USER=${_USER}" \
	-t mundana/site .
