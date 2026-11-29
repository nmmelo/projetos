#!/bin/bash
# Agente do HAProxy (agent-check): uma linha "up" se o nó estiver Synced (wsrep_local_state = 4), senão "down".
state="$(timeout 3 mariadb -uroot --batch --skip-column-names \
  -e "SELECT VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME='WSREP_LOCAL_STATE'" 2>/dev/null)"
if [ "$state" = "4" ]; then echo "up"; else echo "down"; fi
