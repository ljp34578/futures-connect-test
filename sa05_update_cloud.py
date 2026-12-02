# -*- coding: utf-8 -*-
"""SA05 每日定时更新（本机 / GitHub Actions 通用，只需 pytdx）

基线从仓库 data/ 读取，拉公网增量，合并后续算衍生字段，写回 data/。
幂等：已存在的键只覆盖行情字段、不重复续算衍生字段，重复跑不会让 jzss 漂移。
夜盘：接口 date=T 的 21:00-23:59 属上一交易日，映射到本地 date=T-1；
      同日按自然时间升序（日盘 09:15→15:00 在前，夜盘 21:15→23:00 在后）。
"""
import csv, os
from pytdx.exhq import TdxExHq_API

DATA_DIR = os.environ.get('SA05_DATA_DIR', 'data')
DAILY = os.path.join(DATA_DIR, 'SA05_daily.csv')
M15 = os.path.join(DATA_DIR, 'SA05_15m.csv')

SERVERS = [
    "116.205.143.214", "112.74.214.43", "120.25.218.6",
    "43.139.173.246", "159.75.90.107", "106.52.170.195",
    "139.9.191.175", "175.24.47.69", "150.158.9.199",
    "150.158.20.127", "49.235.119.116", "49.234.13.160",
]
CODE, MARKET, XL, PORT = 'SA2705', 28, 5.0333764, 7727


def connect():
    for ip in SERVERS:
        api = TdxExHq_API(raise_exception=False, auto_retry=False)
        try:
            if api.connect(ip, PORT, time_out=3):
                return api, ip
        except Exception:
            pass
    raise SystemExit('RESULT: FAIL - no 7727 server reachable')


def load(path):
    with open(path, encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def save(path, rows, fields):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def is_night(k):
    h = int(k[11:13])
    return h >= 21 or h < 3


def update_daily(api):
    rows = load(DAILY)
    last_date = rows[-1]['date']
    bars = api.get_instrument_bars(4, MARKET, CODE, 0, 20)
    inc = [b for b in bars if b['datetime'][:10] > last_date]
    print(f'DAILY 基线 {len(rows)}行 末{last_date}  拉到{len(bars)}根  增量{len(inc)}根')

    pre = rows[-1]
    jzss = float(pre['jzss']); jzssjq = float(pre['jzssjq'])
    jq_major, jq_minor = pre['qis_jieqi'].split('.')
    jz_major, jz_minor = pre['jiazi'].split('.')
    P0 = float(pre['P0']); P0jq = float(pre['P0jq'])
    fields = list(rows[0].keys())

    for b in inc:
        jzss += 1; jzssjq += 1
        jq_major = int(jq_major) + 1; jz_major = int(jz_major) + 1
        rows.append({
            'date': b['datetime'][:10], 'code': CODE,
            'open': b['open'], 'high': b['high'], 'low': b['low'], 'close': b['close'],
            'volume': int(b['trade']), 'hold': int(b['position']), 'settle': 0,
            'qis_jieqi': f'{jq_major}.{jq_minor}', 'jiazi': f'{jz_major}.{jz_minor}',
            'jzss': int(jzss), 'P0': P0,
            'u0': round(P0 + XL * jzss, 2), 'w0': round(P0 - XL * jzss, 2),
            'jzssjq': int(jzssjq), 'P0jq': P0jq,
            'u0jq': round(P0jq + XL * jzssjq, 2), 'w0jq': round(P0jq - XL * jzssjq, 2),
            'P0CC': '', 'P0jqcc': '', 'hy': 0,
        })
    save(DAILY, rows, fields)
    print(f'DAILY 写回 {len(rows)}行 末{rows[-1]["date"]} close={rows[-1]["close"]}')
    return len(inc)


def update_15m(api):
    rows = load(M15)
    lmap = {r['date']: r for r in rows}
    last_day = max(r['date'][:10] for r in rows)
    bars = api.get_instrument_bars(1, MARKET, CODE, 0, 8000)
    print(f'15M   基线 {len(rows)}行 末日{last_day}  拉到{len(bars)}根 末{bars[-1]["datetime"]}')

    days = sorted({b['datetime'][:10] for b in bars})
    prev = {days[i]: days[i - 1] for i in range(1, len(days))}
    first_local = min(r['date'][:10] for r in rows)
    if days[0] not in prev and first_local < days[0]:
        prev[days[0]] = first_local

    api_map = {}
    for b in bars:
        k = b['datetime'][:16]
        lk = (prev.get(k[:10], k[:10]) + k[10:]) if is_night(k) else k
        api_map[lk + ':00'] = b
    inc_keys = [k for k in api_map if k[:10] >= last_day]

    last = rows[-1]
    jzss_base = float(last['jzss'])
    P0 = last['P0']
    # 节气/甲子是日级编码，权威口径在日线库（update_data.py 按节气表+甲子基准算出）。
    # 绝不能用末值 + step 外推——那会产生 46.2/37.11 这类格式与数值全错的脏数据。
    # update_daily() 已先把日线更新到最新，这里直接按日期查表。
    qj_map = {}
    for dr in load(DAILY):
        qj_map[dr['date']] = (dr['qis_jieqi'], dr['jiazi'])
    # 只对新日期续算 step；last_day 已存在的键只覆盖行情，避免重复跑 jzss 漂移
    new_days = sorted({k[:10] for k in inc_keys if k[:10] > last_day})
    day_step = {d: i + 1 for i, d in enumerate(new_days)}

    added = 0
    for k in inc_keys:
        b = api_map[k]
        if k in lmap:
            lmap[k].update({
                'open': b['open'], 'high': b['high'], 'low': b['low'], 'close': b['close'],
                'volume': int(b['trade']), 'hold': int(b['position']),
            })
        else:
            added += 1
            step = day_step.get(k[:10], 0)
            qj, jz = qj_map.get(k[:10], (None, None))
            if qj is None:
                raise SystemExit(f'RESULT: FAIL 日线缺 {k[:10]} 的节气/甲子，拒绝写脏值')
            lmap[k] = {
                'date': k, 'code': CODE,
                'open': b['open'], 'high': b['high'], 'low': b['low'], 'close': b['close'],
                'volume': int(b['trade']), 'hold': int(b['position']), 'settle': 0,
                'qis_jieqi': qj, 'jiazi': jz,
                'jzss': int(jzss_base + step), 'P0': P0, 'hy': 0, 'fill': 0,
            }
    # 校正全部已有行的节气/甲子（幂等；修复历史上外推写错的行，如 11-26~12-01）
    fixed = 0
    for k, r in lmap.items():
        qj, jz = qj_map.get(k[:10], (None, None))
        if qj is None:
            continue
        if r.get('qis_jieqi') != qj or r.get('jiazi') != jz:
            r['qis_jieqi'], r['jiazi'] = qj, jz
            fixed += 1

    merged = [lmap[k] for k in sorted(lmap, key=lambda k: (k[:10], k[11:16]))]
    save(M15, merged, list(rows[0].keys()))
    print(f'15M   新增{added}行  覆盖{len(inc_keys)-added}行  节气甲子校正{fixed}行  写回{len(merged)}行 末{merged[-1]["date"]}')

    # 夜盘顺序断言
    for d in sorted({k[:10] for k in inc_keys})[-5:]:
        ts = [k[11:16] for k in lmap if k[:10] == d]
        day = [t for t in ts if t < '18:00']; night = [t for t in ts if t >= '21:00']
        if day and night and day[-1] >= night[0]:
            raise SystemExit(f'RESULT: FAIL 夜盘顺序错误 {d}: 日盘末{day[-1]}>=夜盘首{night[0]}')
    return added


def main():
    api, ip = connect()
    print('SERVER:', ip)
    nd = update_daily(api)
    nm = update_15m(api)
    api.disconnect()
    print(f'RESULT: PASS  日线+{nd}  15m+{nm}')


if __name__ == '__main__':
    main()
