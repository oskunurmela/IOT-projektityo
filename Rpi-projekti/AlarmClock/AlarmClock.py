import os
import time
import threading
from datetime import datetime, timedelta

import requests
from smbus2 import SMBus
import RPi.GPIO as GPIO
import seeed_dht
import telebot

LCD_ADDR = 0x3E
I2C_BUS = 1
CMD = 0x80
DATA = 0x40

BUTTON_GPIO = 6
BUZZER_PIN = 16
DHT_PIN = 26

ALARM_ADD_MINUTES = 1
ALARM_SCREEN_TIMEOUT = 5
LONG_PRESS_TIME = 2.0
PROGRAM_AUTO_EXIT = 3000

HOLD_START_DELAY = 0.18
REPEAT_INTERVAL_START = 0.16
REPEAT_INTERVAL_MIN = 0.02
REPEAT_ACCEL_PER_SEC = 0.55

DEFAULT_BUZZ_HZ = 1000
DEFAULT_BUZZ_DUTY = 5
MIN_BUZZ_HZ = 50
MAX_BUZZ_HZ = 10000

AZURE_URL = "https://rpi-lampotila-bkdtbhbedzejc4g2.swedencentral-01.azurewebsites.net/api/update"
AZURE_SEND_INTERVAL = 10

buzz_cfg = {"hz": DEFAULT_BUZZ_HZ, "duty": DEFAULT_BUZZ_DUTY}
buzz_cfg_lock = threading.Lock()

buzzer_pwm = {"pwm": None}
buzzer_pwm_lock = threading.Lock()

def buzzer_pwm_init():
    with buzzer_pwm_lock:
        if buzzer_pwm["pwm"] is None:
            buzzer_pwm["pwm"] = GPIO.PWM(BUZZER_PIN, DEFAULT_BUZZ_HZ)
            buzzer_pwm["pwm"].start(0)

def buzzer_start(hz=None, duty=None):
    if hz is None or duty is None:
        with buzz_cfg_lock:
            if hz is None:
                hz = buzz_cfg["hz"]
            if duty is None:
                duty = buzz_cfg["duty"]

    hz = int(max(MIN_BUZZ_HZ, min(MAX_BUZZ_HZ, int(hz))))
    duty = int(max(0, min(100, int(duty))))

    buzzer_pwm_init()
    with buzzer_pwm_lock:
        p = buzzer_pwm["pwm"]
        p.ChangeFrequency(hz)
        p.ChangeDutyCycle(duty)

def buzzer_stop():
    with buzzer_pwm_lock:
        p = buzzer_pwm["pwm"]
        if p is not None:
            p.ChangeDutyCycle(0)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Missing TELEGRAM_BOT_TOKEN env var. Set it before running.")

bot = telebot.TeleBot(TOKEN)

last_chat_id = {"v": None}
last_chat_lock = threading.Lock()

shared_temp = {"value": "--C", "ts": 0.0}
temp_lock = threading.Lock()

alarm_ts = {"v": None}
alarm_lock = threading.Lock()

def _set_alarm_epoch(epoch_seconds):
    with alarm_lock:
        alarm_ts["v"] = epoch_seconds

def _get_alarm_epoch():
    with alarm_lock:
        return alarm_ts["v"]

def add_alarm_minutes(mins: int):
    now_dt = datetime.now()
    now_epoch = now_dt.timestamp()

    ts = _get_alarm_epoch()

    if ts is None or ts <= now_epoch:
        base = now_dt.replace(second=0, microsecond=0)
        new_dt = base + timedelta(minutes=mins)
    else:
        base = datetime.fromtimestamp(ts).replace(second=0, microsecond=0)
        new_dt = base + timedelta(minutes=mins)

    _set_alarm_epoch(new_dt.timestamp())

alarm_ringing = {"v": False}
alarm_ringing_lock = threading.Lock()

def _set_alarm_ringing(v: bool):
    with alarm_ringing_lock:
        alarm_ringing["v"] = v

def _get_alarm_ringing() -> bool:
    with alarm_ringing_lock:
        return alarm_ringing["v"]

def alarm_stop():
    _set_alarm_ringing(False)
    buzzer_stop()
    _set_alarm_epoch(None)

clock_icon = [
    0b00100,
    0b01110,
    0b01110,
    0b01110,
    0b11111,
    0b00100,
    0b00000,
    0b00000,
]

thermo_icon = [
    0b00100,
    0b01010,
    0b01010,
    0b01010,
    0b01110,
    0b01110,
    0b01110,
    0b00100,
]

def lcd_cmd(bus, c):
    bus.write_byte_data(LCD_ADDR, CMD, c)
    time.sleep(0.002)

def lcd_data(bus, d):
    bus.write_byte_data(LCD_ADDR, DATA, d)

def lcd_clear(bus):
    lcd_cmd(bus, 0x01)
    time.sleep(0.05)

def lcd_init(bus):
    time.sleep(0.05)
    lcd_cmd(bus, 0x38)
    lcd_cmd(bus, 0x39)
    lcd_cmd(bus, 0x14)
    lcd_cmd(bus, 0x70)
    lcd_cmd(bus, 0x56)
    lcd_cmd(bus, 0x6C)
    time.sleep(0.2)
    lcd_cmd(bus, 0x38)
    lcd_cmd(bus, 0x0C)
    lcd_clear(bus)

def lcd_set_cursor(bus, row, col):
    lcd_cmd(bus, (0x80 if row == 0 else 0xC0) + col)

def lcd_write_line(bus, row, s):
    s = (s or "")[:16].ljust(16)
    lcd_set_cursor(bus, row, 0)
    for ch in s:
        lcd_data(bus, ord(ch))

def lcd_write_bytes(bus, row, col, bytes_list):
    lcd_set_cursor(bus, row, col)
    for b in bytes_list:
        lcd_data(bus, b)

def lcd_create_char(bus, location, pattern):
    lcd_cmd(bus, 0x40 | (location << 3))
    for row in pattern:
        lcd_data(bus, row)
    lcd_cmd(bus, 0x80)

def dht_reader_thread(dht, stop_flag):
    while not stop_flag["v"]:
        t = time.time()
        try:
            humi, temp = dht.read()
            temp_value = f"{int(round(temp)):2d}C"
        except Exception:
            temp_value = "--C"

        with temp_lock:
            shared_temp["value"] = temp_value
            shared_temp["ts"] = t

        time.sleep(1.0)

def azure_sender_thread(stop_flag):
    while not stop_flag["v"]:
        with temp_lock:
            tv = shared_temp["value"]

        if tv != "--C":
            try:
                temp_numeric = int(tv.replace("C", "").strip())
                payload = {
                    "temperature": temp_numeric,
                    "timestamp": datetime.now().isoformat()
                }
                response = requests.post(AZURE_URL, json=payload, timeout=5)
                print(f"[Azure] Sent {temp_numeric}°C → HTTP {response.status_code}")
            except Exception as e:
                print(f"[Azure] Send failed: {e}")
        else:
            print("[Azure] No valid temperature reading, skipping send.")

        for _ in range(AZURE_SEND_INTERVAL * 10):
            if stop_flag["v"]:
                break
            time.sleep(0.1)

@bot.message_handler(commands=["start"])
def on_start(message):
    with last_chat_lock:
        last_chat_id["v"] = message.chat.id
    bot.reply_to(
        message,
        "OK!\n"
        "• /status = lämpötila ja herätysaika\n"
        "• /temp = lämpötila heti\n"
        "• /alarm HH:MM = aseta hälytys\n"
        "• /alarm +N = lisää minuutteja\n"
        "• /alarm off = poista\n"
        "• /buzz = buzzer status\n"
        "• /buzz HZ VOL = aseta (esim. /buzz 2000 30)\n"
        "• /buzz test = testi\n"
        "• /buzz off = hiljaa\n"
    )

@bot.message_handler(commands=["temp"])
def on_temp(message):
    with last_chat_lock:
        last_chat_id["v"] = message.chat.id

    with temp_lock:
        tv = shared_temp["value"]
        age = time.time() - shared_temp["ts"]

    if tv == "--C":
        bot.reply_to(message, "Lämpötilaa ei saatu (DHT epäonnistui).")
    else:
        bot.reply_to(message, f"Lämpötila nyt: {tv} (päivitetty {int(age)} s sitten)")

@bot.message_handler(commands=["alarm"])
def on_alarm(message):
    with last_chat_lock:
        last_chat_id["v"] = message.chat.id

    parts = message.text.strip().split(maxsplit=1)

    if len(parts) == 1:
        ts = _get_alarm_epoch()
        if not ts:
            bot.reply_to(message, "Hälytys: OFF\nAseta: /alarm HH:MM tai /alarm +N tai /alarm off")
        else:
            at = datetime.fromtimestamp(ts).strftime("%H:%M")
            bot.reply_to(message, f"Hälytys asetettu: {at}\nPoista: /alarm off\nLisää: /alarm +5")
        return

    arg = parts[1].strip().lower()
    now = time.time()

    if arg in ("off", "0", "pois", "stop"):
        try:
            alarm_stop()
        except Exception:
            _set_alarm_epoch(None)
        bot.reply_to(message, "Hälytys poistettu.")
        return

    if arg.startswith("+"):
        try:
            mins = int(arg[1:])
            if mins <= 0:
                raise ValueError()
        except Exception:
            bot.reply_to(message, "Käytä: /alarm +N (esim. /alarm +5)")
            return

        if _get_alarm_ringing():
            alarm_stop()

        add_alarm_minutes(mins)
        ts2 = _get_alarm_epoch()
        bot.reply_to(message, f"Hälytys +{mins} min → {datetime.fromtimestamp(ts2).strftime('%H:%M')}")
        return

    try:
        hh, mm = arg.split(":")
        hh = int(hh)
        mm = int(mm)
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError()
    except Exception:
        bot.reply_to(message, "Käytä: /alarm HH:MM (esim. /alarm 07:30) tai /alarm +5 tai /alarm off")
        return

    if _get_alarm_ringing():
        alarm_stop()

    now_dt = datetime.now()
    target = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
    target_ts = target.timestamp()
    if target_ts <= now:
        target_ts += 24 * 60 * 60

    _set_alarm_epoch(target_ts)
    bot.reply_to(message, f"Hälytys asetettu: {datetime.fromtimestamp(target_ts).strftime('%H:%M')}")

@bot.message_handler(commands=["buzz"])
def on_buzz(message):
    with last_chat_lock:
        last_chat_id["v"] = message.chat.id

    parts = message.text.strip().split(maxsplit=1)

    if len(parts) == 1:
        with buzz_cfg_lock:
            hz = buzz_cfg["hz"]
            duty = buzz_cfg["duty"]
        bot.reply_to(
            message,
            f"Buzzer: {hz} Hz, volume {duty}%\n"
            f"Aseta: /buzz HZ VOL (esim. /buzz 2000 30)\n"
            f"Testi: /buzz test\n"
            f"Hiljaa: /buzz off"
        )
        return

    arg = parts[1].strip().lower()

    if arg in ("off", "0", "stop", "hiljaa"):
        buzzer_stop()
        bot.reply_to(message, "Buzzer OFF.")
        return

    if arg == "test":
        buzzer_start()
        time.sleep(0.5)
        buzzer_stop()
        bot.reply_to(message, "Testi OK.")
        return

    try:
        hz_s, vol_s = parts[1].split()
        hz = int(hz_s)
        duty = int(vol_s)
    except Exception:
        bot.reply_to(message, "Käytä: /buzz HZ VOL (esim. /buzz 2000 30) tai /buzz test tai /buzz off")
        return

    hz = int(max(MIN_BUZZ_HZ, min(MAX_BUZZ_HZ, hz)))
    duty = int(max(0, min(100, duty)))

    with buzz_cfg_lock:
        buzz_cfg["hz"] = hz
        buzz_cfg["duty"] = duty

    if _get_alarm_ringing():
        buzzer_start(hz=hz, duty=duty)

    bot.reply_to(message, f"Asetettu: {hz} Hz, volume {duty}%")

@bot.message_handler(commands=["status"])
def on_status(message):
    with last_chat_lock:
        last_chat_id["v"] = message.chat.id

    with temp_lock:
        tv = shared_temp["value"]
        age = time.time() - shared_temp["ts"]

    ts = _get_alarm_epoch()
    ringing = _get_alarm_ringing()

    if tv == "--C":
        temp_line = "Lämpötila: -- (DHT epäonnistui)"
    else:
        temp_line = f"Lämpötila: {tv} (päivitetty {int(age)} s sitten)"

    if ringing:
        alarm_line = "Hälytys: SOINEE! (kuittaa napista)"
    elif ts:
        alarm_line = f"Hälytys: {datetime.fromtimestamp(ts).strftime('%H:%M')}"
    else:
        alarm_line = "Hälytys: OFF"

    bot.reply_to(message, f"{temp_line}\n{alarm_line}")

def telegram_temp_live_updater(stop_flag):
    last_msg_id = {"v": None}
    last_text = {"v": None}

    next_send = time.time() + 1.0
    while not stop_flag["v"]:
        now = time.time()
        if now >= next_send:
            next_send = now + 1.0

            with last_chat_lock:
                cid = last_chat_id["v"]
            if cid is None:
                time.sleep(0.1)
                continue

            with temp_lock:
                tv = shared_temp["value"]
                age = now - shared_temp["ts"]

            ts = _get_alarm_epoch()
            ringing = _get_alarm_ringing()
            with buzz_cfg_lock:
                hz = buzz_cfg["hz"]
                duty = buzz_cfg["duty"]

            if ringing:
                alarm_part = "ALARM ON (kuittaa napista)"
            else:
                alarm_part = "OFF" if not ts else datetime.fromtimestamp(ts).strftime("%H:%M")

            if tv == "--C":
                text = f"--C\nAlarm: {alarm_part}\nBuzz: {hz}Hz {duty}%"
            else:
                text = f"{tv} (ikä {int(age)}s)\nAlarm: {alarm_part}\nBuzz: {hz}Hz {duty}%"

            if text == last_text["v"]:
                time.sleep(0.05)
                continue

            try:
                if last_msg_id["v"] is None:
                    m = bot.send_message(cid, text)
                    last_msg_id["v"] = m.message_id
                else:
                    bot.edit_message_text(text, chat_id=cid, message_id=last_msg_id["v"])
                last_text["v"] = text
            except Exception as e:
                print(f"[Telegram] update failed: {e}")
                try:
                    m = bot.send_message(cid, text)
                    last_msg_id["v"] = m.message_id
                    last_text["v"] = text
                except Exception as e2:
                    print(f"[Telegram] send failed: {e2}")

        time.sleep(0.05)

def main():
    GPIO.setmode(GPIO.BCM)

    GPIO.setup(BUZZER_PIN, GPIO.OUT)
    GPIO.output(BUZZER_PIN, GPIO.LOW)
    buzzer_pwm_init()
    buzzer_stop()

    GPIO.setup(BUTTON_GPIO, GPIO.IN, pull_up_down=GPIO.PUD_UP)

    dht = seeed_dht.DHT("11", DHT_PIN)

    dht_stop = {"v": False}
    dht_thread = threading.Thread(target=dht_reader_thread, args=(dht, dht_stop), daemon=True)
    dht_thread.start()

    azure_stop = {"v": False}
    azure_thread = threading.Thread(target=azure_sender_thread, args=(azure_stop,), daemon=True)
    azure_thread.start()

    screen_mode = "clock"
    prev_screen_mode = None
    last_press_ts = 0.0

    start_time = time.time()
    should_exit = {"v": False}

    press_start = None
    was_down = False

    alarm_notified = False

    hold_active = False
    hold_added_once = False
    hold_next_repeat = 0.0

    def poll_button():
        nonlocal press_start, was_down, screen_mode, last_press_ts, alarm_notified
        nonlocal hold_active, hold_added_once, hold_next_repeat

        down = (GPIO.input(BUTTON_GPIO) == 0)
        now_t = time.time()

        if down and not was_down:
            press_start = now_t
            hold_active = False
            hold_added_once = False
            hold_next_repeat = 0.0

        if down and was_down and press_start is not None:
            if (screen_mode == "alarm") and (not _get_alarm_ringing()):
                held = now_t - press_start
                if held >= HOLD_START_DELAY:
                    if not hold_active:
                        hold_active = True
                        hold_next_repeat = now_t
                    interval = REPEAT_INTERVAL_START - REPEAT_ACCEL_PER_SEC * (held - HOLD_START_DELAY)
                    if interval < REPEAT_INTERVAL_MIN:
                        interval = REPEAT_INTERVAL_MIN

                    if now_t >= hold_next_repeat:
                        add_alarm_minutes(ALARM_ADD_MINUTES)
                        last_press_ts = now_t
                        hold_added_once = True
                        hold_next_repeat = now_t + interval

        if (not down) and was_down and press_start is not None:
            dur = now_t - press_start
            press_start = None

            if _get_alarm_ringing():
                alarm_stop()
                alarm_notified = False
                screen_mode = "clock"
                last_press_ts = now_t
            else:
                if (screen_mode == "alarm") and hold_added_once:
                    last_press_ts = now_t
                else:
                    if (dur >= LONG_PRESS_TIME) and (screen_mode == "clock"):
                        should_exit["v"] = True
                    else:
                        last_press_ts = now_t
                        if screen_mode == "clock":
                            screen_mode = "alarm"
                        else:
                            add_alarm_minutes(ALARM_ADD_MINUTES)

            hold_active = False
            hold_added_once = False
            hold_next_repeat = 0.0

        was_down = down

    telegram_stop = {"v": False}
    tg_thread = threading.Thread(
        target=lambda: bot.infinity_polling(timeout=30, long_polling_timeout=30),
        daemon=True
    )
    tg_thread.start()

    live_thread = threading.Thread(target=telegram_temp_live_updater, args=(telegram_stop,), daemon=True)
    live_thread.start()

    with SMBus(I2C_BUS) as bus:
        lcd_init(bus)
        lcd_create_char(bus, 0, clock_icon)
        lcd_create_char(bus, 1, thermo_icon)

        try:
            while True:
                poll_button()

                now = datetime.now()
                t = time.time()

                if should_exit["v"]:
                    lcd_write_line(bus, 0, "Sammutus...")
                    lcd_write_line(bus, 1, "")
                    time.sleep(0.5)
                    break

                if t - start_time > PROGRAM_AUTO_EXIT:
                    lcd_write_line(bus, 0, "Sammuu...")
                    lcd_write_line(bus, 1, "")
                    time.sleep(0.5)
                    break

                if _get_alarm_ringing():
                    buzzer_start()
                    lcd_write_line(bus, 0, "HERATYS!")
                    lcd_write_line(bus, 1, "Paina nappia")

                    if not alarm_notified:
                        with last_chat_lock:
                            cid = last_chat_id["v"]
                        if cid is not None:
                            try:
                                bot.send_message(cid, "HERÄTYS! (kuittaa napista)")
                            except Exception as e:
                                print(f"[Telegram] alarm notify failed: {e}")
                        alarm_notified = True

                    time.sleep(0.05)
                    continue

                if screen_mode == "alarm" and (t - last_press_ts) > ALARM_SCREEN_TIMEOUT:
                    screen_mode = "clock"

                ts = _get_alarm_epoch()
                if (not _get_alarm_ringing()) and ts and t >= ts:
                    _set_alarm_ringing(True)
                    buzzer_start()
                    screen_mode = "clock"
                    alarm_notified = False
                    time.sleep(0.05)
                    continue

                if screen_mode != prev_screen_mode:
                    lcd_clear(bus)
                    prev_screen_mode = screen_mode

                ts = _get_alarm_epoch()

                if screen_mode == "clock":
                    time_str = now.strftime("%H:%M:%S")

                    if ts:
                        alarm_time = datetime.fromtimestamp(ts).strftime("%H:%M")
                        left = time_str[:8]

                        lcd_write_line(bus, 0, " " * 16)
                        lcd_set_cursor(bus, 0, 0)
                        for ch in left + " ":
                            lcd_data(bus, ord(ch))
                        lcd_data(bus, 0)
                        for ch in alarm_time:
                            lcd_data(bus, ord(ch))

                        cur_len = len(left) + 1 + 1 + len(alarm_time)
                        for _ in range(16 - cur_len):
                            lcd_data(bus, ord(" "))
                    else:
                        lcd_write_line(bus, 0, time_str)

                    date = now.strftime("%d.%m.%Y")
                    lcd_write_line(bus, 1, date.ljust(16))

                    with temp_lock:
                        tv = shared_temp["value"]

                    temp3 = tv.replace(" ", "")[:3].rjust(3)
                    lcd_write_bytes(bus, 1, 12, [1, ord(temp3[0]), ord(temp3[1]), ord(temp3[2])])

                else:
                    lcd_write_line(bus, 0, now.strftime("%H:%M:%S"))
                    if ts:
                        alarm_time = datetime.fromtimestamp(ts).strftime("%H:%M")
                        lcd_write_line(bus, 1, f"Heratys {alarm_time}")
                    else:
                        lcd_write_line(bus, 1, "Heratys: -")

                time.sleep(0.05)

        finally:
            telegram_stop["v"] = True
            dht_stop["v"] = True
            azure_stop["v"] = True
            try:
                alarm_stop()
                with buzzer_pwm_lock:
                    if buzzer_pwm["pwm"] is not None:
                        buzzer_pwm["pwm"].stop()
                        buzzer_pwm["pwm"] = None
            except Exception:
                pass
            GPIO.cleanup()

if __name__ == "__main__":
    main()