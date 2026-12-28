# -*- coding: utf-8 -*-
"""0.5.0 指令/候选逻辑自测（不依赖 AstrBot）：python selftest.py"""
import commands as c
P = ("唱", "点歌", "来一首", "翻唱")
def q_of(t):
    return c.parse_command(t, P) or c.natural_song(t)
cases = [
    ("唱 晴天", "晴天"), ("唱一首晴天", "晴天"), ("唱首歌 晴天", "晴天"), ("点歌 晴天", "晴天"),
    ("来一首 晴天", "晴天"), ("翻唱 晴天", "晴天"), ("我想听你唱 晴天", "晴天"), ("我要听你唱 晴天", "晴天"),
    ("给我唱一首 晴天", "晴天"), ("点一首 晴天", "晴天"), ("那点一首 晴天", "晴天"), ("再唱一个 晴天", "晴天"),
    ("张靓颖唱的 她", "张靓颖-她"), ("唱《晴天》吧", "晴天"), ("唱 慢慢喜欢你 吧", "慢慢喜欢你"),
    ("唱歌好好听", None), ("你唱得真好", None), ("唱啊", None), ("今天天气不错", None), ("你唱这首歌", None), ("想听", None),
]
bad = 0
for t, want in cases:
    got = q_of(t)
    if got != want:
        bad += 1; print("FAIL q_of(%r) = %r, want %r" % (t, got, want))
play = [("放 02 逆光", "02 逆光"), ("放一首 逆光", "逆光"), ("放歌 逆光", "逆光"), ("放晴天", None), ("唱 晴天", None)]
for t, want in play:
    got = c.parse_play(t)
    if got != want:
        bad += 1; print("FAIL parse_play(%r) = %r, want %r" % (t, got, want))
for t, n, want in [("2", 3, 2), ("第2个", 3, 2), ("第二个", 3, 2), ("0", 3, 0), ("算了", 3, 0), ("取消", 3, 0), ("5", 3, None), ("3", 3, 3), ("好", 3, None)]:
    got = c.pick_index(t, n)
    if got != want:
        bad += 1; print("FAIL pick_index(%r,%d) = %r, want %r" % (t, n, got, want))
for t, want in [("原唱吴青峰那版", True), ("应该是2", True), ("今天吃什么", False), ("3", True)]:
    if c.looks_pick(t) != want:
        bad += 1; print("FAIL looks_pick(%r) = %r" % (t, c.looks_pick(t)))
hits = [
    {"title": "晴天（周杰伦原唱）", "up": "周杰伦", "durationSec": 269, "bvid": "a"},
    {"title": "晴天 - 翻唱", "up": "某翻唱歌手", "durationSec": 250, "bvid": "b"},
    {"title": "晴天 吉他版", "up": "吉他手", "durationSec": 200, "bvid": "c"},
]
for t, want in [("2", 2), ("第3个", 3), ("原唱 周杰伦 那版", 1), ("周杰伦", 1), ("吉他手", 3), ("0", 0), ("算了", 0), ("随便说点什么", None)]:
    got = c.match_hit(t, hits)
    if got != want:
        bad += 1; print("FAIL match_hit(%r) = %r, want %r" % (t, got, want))
if not (c.similar("晴天", "晴天 周杰伦") and not c.similar("晴天", "雨天") and c.similar("雨", "雨爱")):
    bad += 1; print("FAIL similar")
if c.fmt(269) != "4:29" or c.fmt(0) != "?":
    bad += 1; print("FAIL fmt", c.fmt(269), c.fmt(0))
line = c.hit_line(0, hits[0])
if line != "1. 晴天（周杰伦原唱）（周杰伦 · 4:29）":
    bad += 1; print("FAIL hit_line:", line)
if c.wants_song("好想听歌呀") is not True or c.wants_song("今天天气不错") is not False:
    bad += 1; print("FAIL wants_song")
print("selftest:", "ALL OK" if bad == 0 else ("%d FAILED" % bad), "| cases:", len(cases) + len(play) + 9 + 4 + 8)
