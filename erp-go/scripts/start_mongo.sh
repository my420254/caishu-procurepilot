#!/bin/bash
set -e
mkdir -p /home/yang/.local/mongo
if [ ! -x /home/yang/.local/mongo/bin/mongod ]; then
  curl -L --proxy http://127.0.0.1:7897 -o /tmp/mongodb.tgz \
    https://fastdl.mongodb.org/linux/mongodb-linux-x86_64-ubuntu2404-8.0.13.tgz
  tar -xzf /tmp/mongodb.tgz -C /home/yang/.local/mongo --strip-components=1
fi
mkdir -p /home/yang/.local/mongo/data
if ! ss -ltn | grep -q ':27017'; then
  /home/yang/.local/mongo/bin/mongod \
    --dbpath /home/yang/.local/mongo/data \
    --bind_ip 127.0.0.1 \
    --port 27017 \
    --fork \
    --logpath /home/yang/.local/mongo/mongod.log
fi
/home/yang/.local/mongo/bin/mongosh --quiet --eval 'db.runCommand({ ping: 1 })'
