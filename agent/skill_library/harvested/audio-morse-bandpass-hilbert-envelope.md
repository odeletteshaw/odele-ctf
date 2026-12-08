---
id: audio-morse-bandpass-hilbert-envelope
name: 音频摩斯题：先看频谱定位音调，点划靠时长（短 beep=点、长 boop=划）
description: 机器人嗓音音频的摩斯题：先做全局频谱定位摩斯元素所在频段（别锁死在 2.5–3.5kHz 共振峰）；点划靠元素时长区分（短=点、长=划），多个音调只是 beep/boop 音色、不是点划依据。
tags: [misc, crypto, forensics, harvested]
stage: search
domain: [misc, crypto, forensics]
phase: expert
source: harvested
imported_at: 2026-11-27
---

# 音频摩斯题：先看频谱定位音调，点划靠时长（短 beep=点、长 boop=划）

## 触发信号
- 附件是 mp3/wav，时长几十秒，听感是连续的「机器人嗓音」（共振峰合成，基频 100~500 Hz 游走）。
- 题目名/目录名带 robo、robot、beep、boop、communication 之类暗示「机器在说话」。
- 用「响 → 静」固定阈值切分失败（整段一块 on，或切出几百个碎片）。

## 步骤
1. **先做全局频谱，定位摩斯元素在哪个频段**（这一步决定带通范围，别用错频段）：
   ```python
   f, P = scipy.signal.welch(x, sr, nperseg=4096)
   peaks, _ = scipy.signal.find_peaks(P, height=P.max()*0.05, distance=20)
   print([round(f[i]) for i in peaks])
   ```
   强峰所在的低频（几百 Hz）通常就是摩斯元素；高频的宽带瞬态（如 2.5–3.5 kHz）往往是共振峰/谐波噪声，不是元素。
2. **用覆盖所有音调的总能量包络提取元素**（把强峰都框进一个带通，别只取单音调）：
   ```python
   sos = sig.butter(4, [lo, hi], btype='bandpass', fs=sr, output='sos')
   e = np.abs(sig.sosfiltfilt(sos, x)[::hop].reshape(-1, hop)).max(1)
   on = e > 0.12 * e.max()
   ```
   帧长取 ~5 ms、帧内用 `max`（不用 `mean`，会抹平短元素）；合并 < 30 ms 的碎片。
3. **点划靠元素时长区分，不是音调**：短元素（beep/bi）= 点，长元素（boop/bu）= 划。取时长的谷值（两个峰之间的分界）做阈值；拿不准时按「4 个同音短元素 = H」这类语义锚点校准方向。
4. **间隔聚类切字母/单词**：元素间隔（短）/ 字母间隔（中）/ 单词间隔（长）三级，按间隔的谷值分界。
5. 查标准 A–Z 摩斯表，**通读语义**：明文通常是一句提示语（"HELLO WHAT IS THE KEY IT IS ..."），key 常是句中强调的词（如 BOOPBEEP），直接包外层格式提交（大小写按平台要求）。

## 证据
- robomunication 类：全局频谱强峰 ≈ 301 / 549 Hz 两个音调（beep/boop 音色），但点划靠**时长**区分——短 beep=点、长 boop=划，解码得 "HELLO WHAT IS THE KEY IT IS BOOPBEEP"，key=BOOPBEEP。
- 反证：2.5–3.5 kHz 带通切出的「瞬态簇」间距 150–220 ms 几乎均匀，无法区分点/划/字母间隔——那是共振峰切换，不是摩斯元素。

## 坑
- **别锁死 2.5–3.5 kHz 或任意固定频段**：先看频谱找强峰，再定带通范围；摩斯元素在基频附近（数百 Hz），共振峰瞬态在高频。
- **点划靠时长，别被音调带偏**：多个音调（beep/boop）只是音色差异，不是点划编码；用音调区分会得到「间距均匀、分不出点划」的假象。
- **别用 `mean` 做帧内聚合**：短元素会被稀释到噪声水平，用 `max`。
- 自动转写必须做语义自检；解出 90% E/T 说明过分割，改人工看频谱转写。
- macOS 无 ffmpeg/sox 时：`afconvert -f WAVE -d LEI16@44100 -c 1 in.mp3 out.wav` 可用。
