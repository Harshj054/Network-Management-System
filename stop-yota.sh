#!/bin/bash
# Stop the YOTA NMS app processes. The database and Redis containers keep running;
# use `docker compose -f docker-compose.yota.yml stop` to stop those too.
for name in nms_yota_frontend nms_yota_compliance nms_yota_poller nms_yota_backend; do
    screen -S "$name" -X quit 2>/dev/null && echo "$name stopped"
done
