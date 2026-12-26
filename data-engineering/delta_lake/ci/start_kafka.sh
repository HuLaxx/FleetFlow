#!/usr/bin/env bash
# Start a single-node KRaft Kafka broker on 127.0.0.1:9092 without Docker, verify the
# release checksum, and create the scenario/benchmark topics (3 partitions each).
set -euo pipefail
VERSION="${KAFKA_VERSION:-3.9.1}"
SCALA="2.13"
DIR="${KAFKA_DIR:-$HOME/kafka-$VERSION}"
FILE="kafka_${SCALA}-${VERSION}.tgz"
LOG="${KAFKA_LOG:-kafka.log}"

if [ ! -x "$DIR/bin/kafka-server-start.sh" ]; then
  tmp="$(mktemp -d)"
  for base in "https://dlcdn.apache.org/kafka/$VERSION" "https://archive.apache.org/dist/kafka/$VERSION"; do
    if curl -fsSL --retry 3 --retry-delay 5 "$base/$FILE" -o "$tmp/$FILE" \
       && curl -fsSL --retry 3 --retry-delay 5 "$base/$FILE.sha512" -o "$tmp/$FILE.sha512"; then
      break
    fi
    echo "download from $base failed, trying the next mirror"
  done
  # Apache publishes "file: HEX HEX ..." in grouped upper case; normalise before comparing.
  want="$(cut -d: -f2- "$tmp/$FILE.sha512" | tr -d ' \n\r' | tr 'A-F' 'a-f')"
  have="$(sha512sum "$tmp/$FILE" | cut -d' ' -f1)"
  if [ "$want" != "$have" ]; then
    echo "SHA-512 mismatch for $FILE"; exit 1
  fi
  echo "SHA-512 verified for $FILE"
  mkdir -p "$DIR"
  tar -xzf "$tmp/$FILE" -C "$DIR" --strip-components=1
fi

CONFIG="$DIR/config/kraft/server.properties"
CLUSTER_ID="$("$DIR/bin/kafka-storage.sh" random-uuid)"
"$DIR/bin/kafka-storage.sh" format --ignore-formatted -t "$CLUSTER_ID" -c "$CONFIG" >/dev/null
LOG_DIR="$(pwd)/kafka-logs" "$DIR/bin/kafka-server-start.sh" -daemon "$CONFIG"

for _ in $(seq 1 60); do
  if "$DIR/bin/kafka-topics.sh" --bootstrap-server 127.0.0.1:9092 --list >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
for topic in ${KAFKA_TOPICS:-fleetflow.delta.scenario fleetflow.delta.bench}; do
  "$DIR/bin/kafka-topics.sh" --bootstrap-server 127.0.0.1:9092 --create --if-not-exists \
    --topic "$topic" --partitions 3 --replication-factor 1
done
"$DIR/bin/kafka-topics.sh" --bootstrap-server 127.0.0.1:9092 --describe | tee -a "$LOG"
