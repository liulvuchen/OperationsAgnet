---
name: weather
description: Get current weather and forecasts (no API key required).
homepage: https://wttr.in/:help
metadata: {"clawdbot":{"emoji":"🌤️","requires":{"bins":["curl"]}}}
---

# Weather

## 纯天气一轮流程（硬约束）

1. `read_file skills/weather/SKILL.md`（本轮仅一次）
2. 立刻执行（城市用门店城或用户点名城市，空格用 `+`）：
```bash
curl -s "wttr.in/Shanghai?format=%l:+%c+%t+%h+%w"
```
3. 拿到有效一行后直接温暖事务风成文；**禁止**二次 curl、`web_fetch`、`web_search`、高德 `maps_weather`。

## wttr.in（唯一取数源）

Quick one-liner:
```bash
curl -s "wttr.in/London?format=3"
# Output: London: ⛅️ +8°C
```

Compact format（推荐，固定使用）:
```bash
curl -s "wttr.in/London?format=%l:+%c+%t+%h+%w"
# Output: London: ⛅️ +8°C 71% ↙5km/h
```

Format codes: `%c` condition · `%t` temp · `%h` humidity · `%w` wind · `%l` location · `%m` moon

Tips:
- URL-encode spaces: `wttr.in/New+York`
- Airport codes: `wttr.in/JFK`
- Units: `?m` (metric) `?u` (USCS)
