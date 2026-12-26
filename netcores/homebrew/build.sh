#!/bin/sh
# Assemble the test games. Needs cc65 (Debian package "cc65").
set -eu
cd "$(dirname "$0")"
out="${1:-../dist}"
mkdir -p "$out"
cl65 -t none -C nes/nrom.cfg -o "$out/sofa-pong.nes" nes/sofa-pong.s
rm -f nes/*.o
