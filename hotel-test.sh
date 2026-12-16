#!/bin/sh
# Runs the hotel edition's automated tests on a server, inside a throw-away container:
#   * it builds the images «aqar-hotel:1.0.0» and «aqar-hotel:test» (nothing else is built, tagged or removed);
#   * the tests run with NO network, read the code read-only, and keep every file they write in the container's /tmp;
#   * no port, no volume and no other container is touched, so a site already running on the server keeps running;
#   * the sites already running come first: the tests get the processor only when those sites leave it idle
#     (--cpu-shares 256), and if the server ever runs short of memory the tests are the first thing stopped
#     (--oom-score-adj 1000), never a site;
#   * all of it runs detached from the console (setsid), so closing the browser tab or losing the connection
#     does not stop it. What the preparation printed is kept in /tmp/hotel-build.log.
#
#   sh deploy/hotel-test.sh           start: build the images, then run the tests, all in the background
#   sh deploy/hotel-test.sh status    how far it got; once finished: the summary, and the container is removed
set -eu
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
cd "$(dirname "$SELF")/.."
NAME=hotel-tests
LOG=/tmp/hotel-build.log
PIDFILE=/tmp/hotel-build.pid

container() { docker ps -a -q -f name="^${NAME}$"; }
preparing() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }
progress() { docker logs "$NAME" 2>&1 | grep -E '^[.EFsxu]+$' | tr -d '\n' | tr -d "$1" | wc -c; }

case "${1:-}" in
run)
    # The background part. The plain command starts it; it is not meant to be typed.
    echo $$ > "$PIDFILE"
    trap 'code=$?; rm -f "$PIDFILE"; [ "$code" -eq 0 ] || echo "== توقف التجهيز بخطأ (الرمز $code). السبب في الأسطر التي قبل هذا السطر."' EXIT
    echo "== 1/3 بناء صورة النظام aqar-hotel:1.0.0 (بدأ $(date -u +%H:%M) UTC)"
    docker build -t aqar-hotel:1.0.0 .
    echo "== 2/3 بناء صورة الاختبار aqar-hotel:test (بدأ $(date -u +%H:%M) UTC)"
    docker build -t aqar-hotel:test -f deploy/Dockerfile.test deploy
    echo "== 3/3 تشغيل الاختبارات (بدأ $(date -u +%H:%M) UTC)"
    docker run -d --name "$NAME" --network none --memory 900m --pids-limit 512 \
        --cpu-shares 256 --oom-score-adj 1000 --user root \
        -v "$PWD":/src:ro -w /src --entrypoint python aqar-hotel:test \
        manage.py test --settings=config.test_settings --noinput > /dev/null
    echo "== بدأت الاختبارات"
    ;;
status)
    if [ -n "$(container)" ]; then
        if [ "$(docker inspect -f '{{.State.Status}}' "$NAME")" = "running" ]; then
            total=$(docker logs "$NAME" 2>&1 | sed -n 's/^Found \([0-9]*\) test.*/\1/p' | head -n 1)
            echo "ما زالت الاختبارات تعمل: انتهى $(progress '') من ${total:-؟}، فشل منها $(progress '.sxu') حتى الآن."
            echo "أعد الأمر بعد دقيقتين."
            exit 0
        fi
        oom=$(docker inspect -f '{{.State.OOMKilled}}' "$NAME")
        docker logs "$NAME" > /tmp/hotel-tests.log 2>&1 || true
        docker rm "$NAME" > /dev/null
        [ "$oom" != "true" ] || echo "توقفت الاختبارات قبل أن تنتهي لأن ذاكرتها (900MB) امتلأت."
        python3 scripts/test_summary.py /tmp/hotel-tests.log || true
        if [ ! -s /tmp/hotel-tests.log ] && [ -s "$LOG" ]; then
            echo "-- آخر ما سُجّل أثناء التجهيز:"
            tail -n 15 "$LOG"
        fi
        [ ! -f "$LOG" ] || mv "$LOG" /tmp/hotel-build.done.log
        echo "(السجل الكامل: /tmp/hotel-tests.log)"
        exit 0
    fi
    if preparing; then
        echo "ما زال التجهيز يعمل في الخلفية، والخطوة الحالية: $(grep '^== ' "$LOG" | tail -n 1 | cut -c4-)"
        echo "أعد الأمر بعد دقيقتين."
        exit 0
    fi
    if [ -s "$LOG" ]; then
        echo "لم تبدأ الاختبارات. آخر ما سُجّل أثناء التجهيز:"
        tail -n 25 "$LOG"
        echo "(السجل الكامل: $LOG)"
        exit 0
    fi
    echo "لا يوجد تشغيل للاختبارات. ابدأه بالأمر: sh deploy/hotel-test.sh"
    ;;
"")
    if [ -n "$(container)" ]; then
        echo "يوجد تشغيل سابق للاختبارات. اعرض نتيجته أولًا: sh deploy/hotel-test.sh status"
        exit 1
    fi
    if preparing; then
        echo "التجهيز يعمل في الخلفية من قبل. اعرض حالته: sh deploy/hotel-test.sh status"
        exit 1
    fi
    : > "$LOG"
    setsid -f sh "$SELF" run >> "$LOG" 2>&1 < /dev/null
    echo "بدأ العمل في الخلفية: بناء الصور، ثم الاختبارات."
    echo "تقدر تقفل الشاشة، ما يتوقف. بعد 10 دقائق اعرض الحالة بالأمر: sh deploy/hotel-test.sh status"
    ;;
*)
    echo "الاستخدام: sh deploy/hotel-test.sh   أو   sh deploy/hotel-test.sh status"
    exit 2
    ;;
esac
