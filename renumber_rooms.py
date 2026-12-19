# One-off: give the rooms their real hotel numbers. Run through "manage.py shell" (see the commands in the chat).
#   - default is a DRY RUN: everything is done inside a transaction and rolled back at the end;
#   - APPLY=1 keeps the changes, but only if the final check passes (otherwise it rolls back by itself).
# The shown name is renewed too («غرفة 1» -> «غرفة 101»).
# Rooms are linked to bookings by their internal id, never by the number, so renaming a room cannot move a booking.
# Rooms numbered 44 and above (and anything else not in the map) are never touched.
import csv
import os
from collections import Counter

from django.conf import settings
from django.db import transaction

from apps.leasing.models import Lease
from apps.ops.models import Expense, MaintenanceRequest
from apps.rooms import services as room_services
from apps.rooms.models import Room

APPLY = os.environ.get("APPLY") == "1"

MAP = {}
for i, new in enumerate(range(101, 113), start=1):
    MAP[str(i)] = str(new)
for i, new in enumerate(range(201, 213), start=13):
    MAP[str(i)] = str(new)
for i, new in enumerate(range(300, 310), start=25):
    MAP[str(i)] = str(new)
for i, new in enumerate(range(401, 410), start=35):
    MAP[str(i)] = str(new)
NEW_GROUND = [f"G{n}" for n in range(1, 6)]
SUITES = {"300", "305"}
UNDER_CONSTRUCTION = {"407", "408", "409"}


class DryRun(Exception):
    pass


def stop(message):
    raise SystemExit("\n✗ توقفت ولم أغيّر شيئًا: " + message)


print("=== الغرف الحالية (قبل أي تعديل) ===")
rooms = list(Room.objects.order_by("sort_key", "number"))
lease_count = Counter(Lease.objects.values_list("room_id", flat=True))
for r in rooms:
    print(f"id={r.pk:<4} رقم={r.number:<6} اسم={r.name or '-':<14} حالة={r.status:<12} وضع يدوي={r.hold or '-':<12} حجوزات={lease_count.get(r.pk, 0)}")

by_number = {}
for r in rooms:
    by_number.setdefault(r.number, []).append(r)
for old in MAP:
    if len(by_number.get(old, [])) != 1:
        stop(f"الغرفة رقم {old} غير موجودة أو مكررة. اللي في القائمة فوق هو الموجود فعلًا.")
for new in list(MAP.values()) + NEW_GROUND:
    if new in by_number:
        stop(f"الرقم {new} موجود مسبقًا. يبدو أن التعديل تم قبل ذلك.")
for old, new in MAP.items():
    if new in UNDER_CONSTRUCTION:
        room = by_number[old][0]
        if room.status == Room.OCCUPIED or Lease.objects.filter(room=room, status__in=[Lease.ACTIVE, Lease.RESERVED]).exists():
            stop(f"الغرفة {old} (ستصير {new}) عليها حجز قائم، ولا يمكن إيقافها. عالجه أولًا.")
    if by_number[old][0].name not in ("", f"غرفة {old}"):
        stop(f"الغرفة {old} لها اسم مكتوب خاص ({by_number[old][0].name}). لن أكتب فوقه.")

untouched = [r.number for r in rooms if r.number not in MAP]
print("\nغرف لن ألمسها:", ", ".join(untouched) or "لا يوجد")

leases_before = {l.pk: (l.room_id, l.number) for l in Lease.objects.all()}
maint_before = dict(MaintenanceRequest.objects.values_list("pk", "room_id"))
expenses_before = dict(Expense.objects.values_list("pk", "room_id"))
room_id_of_old = {old: by_number[old][0].pk for old in MAP}

rows = []
try:
    with transaction.atomic():
        for old, new in MAP.items():
            room = Room.objects.get(pk=room_id_of_old[old])
            # the default name «غرفة 25» is typed into the room, so it would keep showing the old number: clear it (the screen then
            # shows «غرفة <number>» by itself). A suite gets «سويت <number>».
            name = f"سويت {new}" if new in SUITES else ""
            room_services.update_room(room, number=new, name=name, floor=room.floor, price=room.monthly_price,
                                      notes=room.notes, actor="system", nightly_price=room.nightly_price)
            room = Room.objects.get(pk=room.pk)
            if new in UNDER_CONSTRUCTION:
                room_services.set_hold(room, Room.MAINTENANCE, "تحت الإنشاء", "system")
            room_services.sync_room_status(room.pk)
        for number in NEW_GROUND:
            room = room_services.create_room(number=number, floor="الأرضي", actor="system")
            room_services.set_hold(room, Room.MAINTENANCE, "تحت الصيانة", "system")

        # ---- the check: every booking, maintenance request and expense must still sit on the same room ----
        problems = []
        for lease in Lease.objects.select_related("room"):
            old_room_id = leases_before.get(lease.pk, (None, None))[0]
            if old_room_id != lease.room_id:
                problems.append(f"الحجز {lease.number} تغيّرت غرفته")
        if set(leases_before) != set(Lease.objects.values_list("pk", flat=True)):
            problems.append("عدد الحجوزات تغيّر")
        if dict(MaintenanceRequest.objects.values_list("pk", "room_id")) != maint_before:
            problems.append("طلبات الصيانة تغيّرت غرفها")
        if dict(Expense.objects.values_list("pk", "room_id")) != expenses_before:
            problems.append("المصروفات تغيّرت غرفها")
        for old, new in MAP.items():
            if Room.objects.get(pk=room_id_of_old[old]).number != new:
                problems.append(f"الغرفة {old} لم تصر {new}")
        if Room.objects.count() != len(rooms) + len(NEW_GROUND):
            problems.append("عدد الغرف بعد التعديل غير متوقع")
        if problems:
            raise SystemExit("\n✗ فشل الفحص، رجّعت كل شيء كما كان:\n  - " + "\n  - ".join(problems))

        for old, new in MAP.items():
            room = Room.objects.get(pk=room_id_of_old[old])
            ids = sorted(l.number for l in Lease.objects.filter(room=room))
            rows.append((old, new, room.pk, room.display_name, room.status, room.hold or "-", len(ids), " ".join(ids) or "-"))
        for number in NEW_GROUND:
            room = Room.objects.get(number=number)
            rows.append(("جديدة", number, room.pk, room.display_name, room.status, room.hold or "-", 0, "-"))
        if not APPLY:
            raise DryRun()
except DryRun:
    pass

print("\n=== جدول المطابقة: الرقم القديم ← الجديد (المعرّف الداخلي يبقى ثابتًا) ===")
print("| قديم | جديد | معرّف داخلي | الاسم | الحالة | وضع يدوي | عدد الحجوزات | أرقام الحجوزات |")
print("|---|---|---|---|---|---|---|---|")
for row in rows:
    print("| " + " | ".join(str(x) for x in row) + " |")
print(f"\n✓ فحص الحجوزات ({len(leases_before)}) والصيانة ({len(maint_before)}) والمصروفات ({len(expenses_before)}): كلها على نفس الغرفة.")

if APPLY:
    path = settings.DATA_DIR / "room-renumber-report.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["old", "new", "internal_id", "name", "status", "hold", "bookings", "booking_numbers"])
        writer.writerows(rows)
    print(f"✓ تم الحفظ. نسخة الجدول: {path}")
else:
    print("\nهذه تجربة فقط، لم يُحفظ شيء. للتنفيذ الفعلي أعد التشغيل مع APPLY=1.")
