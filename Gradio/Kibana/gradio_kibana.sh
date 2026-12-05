#!/bin/sh

# 1. 현재 실행 중인 스크립트가 위치한 디렉터리 (예: .../Prometheus-monitoring-exporter/Gradio/Kibana)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# 2. 한 단계 상위 디렉터리 (예: .../Prometheus-monitoring-exporter/Gradio)
PARENT_DIR="$(dirname "$SCRIPT_DIR")"

# 3. 두 단계 상위 디렉터리 = 프로젝트 루트 (예: .../Prometheus-monitoring-exporter)
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

echo "스크립트 위치: $SCRIPT_DIR"
echo "1단계 상위: $PARENT_DIR"
echo "프로젝트 루트: $PROJECT_ROOT"

ES_EXPORT_PATH=$PROJECT_ROOT
# ES_EXPORT_PATH=/home/devuser/monitoring/custom_export
# ES_EXPORT_PATH=/c/Users/euiyoung.hwang/Git_Workspace/Prometheus-monitoring-exporter
SERVICE_NAME=es-service-kibana-service

SCRIPTDIR="$( cd -- "$(dirname "$0")" >/dev/null 2>&1 ; pwd -P )"

process_name='/home/devuser/monitoring/custom_export/gradio_kibana.py'
# process_name='$ES_EXPORT_PATH

SCRIPTDIR="$( cd -- "$(dirname "$0")" >/dev/null 2>&1 ; pwd -P )"
cd $SCRIPTDIR

echo "Running Path .. $SCRIPTDIR"

VENV=".venv"

echo "Running ES_EXPORT_PATH .. $ES_EXPORT_PATH/$VENV/"


# Python 3.11.7 with Window
if [ -d "$ES_EXPORT_PATH/$VENV/bin" ]; then
    source $ES_EXPORT_PATH/$VENV/bin/activate
else
    source $ES_EXPORT_PATH/$VENV/Scripts/activate
fi


# See how we were called.
case "$1" in
  start)
        PID=$(ps -ef | grep $process_name | grep -v grep)
        test=$?
        if [ $test -eq 0 ]
        then
          PID=$(ps -ef | grep $process_name | grep -v grep | tr -s ' ' | cut -d " " -f2)
          echo $SERVICE_NAME is Running as $PID
          #kill -9 $PID
        else
          # Start daemon.
          echo "Starting $SERVICE_NAME";
        #   nohup python $SCRIPTDIR/gradio_kibana.py &> /dev/null &
          python $SCRIPTDIR/gradio_kibana.py
        fi
        ;;
  stop)
        # Stop daemons.
        echo "Shutting down $SERVICE_NAME";
        pid=`ps ax | grep -i '/gradio_kibana.py' | grep -v grep | awk '{print $1}'`
        if [ -n "$pid" ]
          then
          kill -9 $pid
         else
          echo "$SERVICE_NAME was not Running"
        fi
        ;;
  restart)
        $0 stop
        sleep 2
        $0 start
        ;;
  status)
        pid=`ps ax | grep -i '/gradio_kibana.py' | grep -v grep | awk '{print $1}'`
        if [ -n "$pid" ]
          then
          echo "$SERVICE_NAME is Running as PID: $pid"
        else
          echo "$SERVICE_NAME is not Running"
        fi
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status}"
        exit 1
esac

