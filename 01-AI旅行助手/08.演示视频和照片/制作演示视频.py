"""Make a narrated storyboard from actual UI captures. macOS say + FFmpeg + Pillow.

Usage: python 制作演示视频.py --ffmpeg /path/to/ffmpeg --workdir /tmp/trip-agent-video
Intermediate voice and frame files stay outside the repository.
"""
import argparse
import json
import math
import re
import subprocess
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

parser = argparse.ArgumentParser()
parser.add_argument('--ffmpeg', default='ffmpeg')
parser.add_argument('--workdir', required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parent
work = Path(args.workdir).resolve()
work.mkdir(parents=True, exist_ok=True)
scenes = json.loads((root / '演示分镜.json').read_text())
font_path = '/System/Library/Fonts/Supplemental/Arial Unicode.ttf'
font = lambda size: ImageFont.truetype(font_path, size)
ink, blue, pale = '#172b48', '#4b79c4', '#eaf1fa'


def wrap(text, draw, fnt, width):
    lines, line = [], ''
    for char in text:
        if draw.textlength(line + char, font=fnt) > width:
            lines.append(line); line = char
        else:
            line += char
    if line:
        lines.append(line)
    return lines


def card(kind):
    im = Image.new('RGB', (1600, 900), '#f7f9fd')
    d = ImageDraw.Draw(im)
    if kind == 'verification':
        title = '导出 JSON 的逐字段对比'
        rows = [
            ('第二天首个景点', '08:40 → 10:00'),
            ('第一天与第三天', '完全相同'),
            ('餐饮、住宿与交通', '保持不变'),
            ('全程费用估算', '¥4,230 → ¥4,230'),
            ('撤销后的 days', '与初始版本完全一致'),
        ]
        note = '依据：实测样例/生成行程.json、调整后行程.json、撤销后行程.json'
    elif kind == 'evaluation':
        title = '验证结果与证据范围'
        rows = [
            ('自动规则测试', '6 / 6 通过（模拟模型返回）'),
            ('真实模型场景', '上海 → 成都，3 天，2 人'),
            ('完整协作流程', '生成 → 审阅 → 应用 → 撤销 → 导出'),
            ('天气与地图', '真实查询返回，页面标注来源'),
            ('尚未测量', '整体推荐准确率、负载与满意度'),
        ]
        note = '一次真实场景不代表所有目的地和预算条件下的稳定成功率。'
    else:
        title = '实测中发现的不足'
        rows = [
            ('语义说明', '时间推迟后，“开门时段”等文案未同步'),
            ('时间安排', '尚未检查餐饮、活动和跨地点通勤冲突'),
            ('实时数据', '价格、房源、班次与开放时间待核验'),
            ('下一步', '地点核准 → 交通时间 → 实时价格来源'),
            ('项目交付', '报告、可运行代码、短视频与验证样例'),
        ]
        note = 'Trip Agent：用户提出约束，AI 提出建议，程序校验，用户决定。'
    d.text((74, 58), title, font=font(48), fill=ink)
    for n, (left, right) in enumerate(rows):
        y = 158 + n * 119
        d.rounded_rectangle((64, y, 1536, y + 98), 14, fill='white', outline='#d6e1ef', width=2)
        d.text((90, y + 28), left, font=font(31), fill=blue)
        d.text((450, y + 28), right, font=font(31), fill=ink)
    d.text((74, 810), note, font=font(25), fill='#62758f')
    return im


def frame(scene, number, subtitle):
    im = Image.new('RGB', (1920, 1080), '#111d31')
    d = ImageDraw.Draw(im)
    d.text((48, 12), f'{number:02d}  {scene["title"]}', font=font(31), fill='white')
    d.text((1410, 20), '真实界面分镜  /  中文合成旁白', font=font(23), fill='#b9c9df')
    content = card(scene['card']) if 'card' in scene else Image.open(root / scene['image']).convert('RGB')
    content = ImageOps.contain(content, (1600, 900), Image.Resampling.LANCZOS)
    im.paste(content, ((1920 - content.width) // 2, 60 + (900 - content.height) // 2))
    lines = wrap(subtitle, d, font(29), 1780)
    for i, line in enumerate(lines[:3]):
        width = d.textlength(line, font=font(29))
        d.text(((1920 - width) / 2, 978 + i * 33), line, font=font(29), fill='white')
    return im


def stamp(t):
    ms = round(t * 1000)
    return f'{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}'


timeline, subtitles, chapters = 0, [], []
clips = []
for n, scene in enumerate(scenes, 1):
    speech_path = work / f'{n:02d}.txt'
    speech_path.write_text(scene['speech'])
    audio_path = work / f'{n:02d}.wav'
    subprocess.run(['say', '-v', 'Tingting (中文（中国大陆）)', '-r', '205', '-f', str(speech_path),
                    '-o', str(audio_path), '--file-format=WAVE', '--data-format=LEI16@22050'], check=True)
    with wave.open(str(audio_path)) as audio:
        duration = audio.getnframes() / audio.getframerate() + .7
    sentences = [x for x in re.split(r'(?<=[。！？])', scene['speech']) if x]
    weights = sum(len(x) for x in sentences)
    elapsed, frames = 0, []
    chapters.append({'start': round(timeline, 3), 'duration': round(duration, 3), 'title': scene['title']})
    for j, sentence in enumerate(sentences):
        dt = duration * len(sentence) / weights
        path = work / f'{n:02d}-{j:02d}.jpg'
        frame(scene, n, sentence).save(path, quality=95)
        frames.extend([f"file '{path}'", f'duration {dt:.6f}'])
        subtitles.append((timeline + elapsed, timeline + elapsed + dt, sentence))
        elapsed += dt
    frames.append(f"file '{path}'")
    listing = work / f'{n:02d}-frames.txt'
    listing.write_text('\n'.join(frames) + '\n')
    clip = work / f'{n:02d}.mp4'
    subprocess.run([args.ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0',
                    '-i', str(listing), '-i', str(audio_path), '-vf', 'fps=15,format=yuv420p',
                    '-af', 'apad=pad_dur=0.7', '-t', f'{duration:.6f}', '-c:v', 'libx264', '-preset', 'fast',
                    '-crf', '20', '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', str(clip)], check=True)
    clips.append(clip)
    timeline += duration
    print(f'{n:02d}: {duration:.1f}s {scene["title"]}', flush=True)

if timeline > 300:
    raise RuntimeError(f'演示超出 5 分钟：{timeline:.1f} 秒，请删减讲稿')
listing = work / 'clips.txt'
listing.write_text('\n'.join(f"file '{path}'" for path in clips) + '\n')
output = root / 'TripAgent演示Demo.mp4'
subprocess.run([args.ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0',
                '-i', str(listing), '-c', 'copy', '-movflags', '+faststart', str(output)], check=True)
(root / '演示字幕.srt').write_text('\n\n'.join(f'{i}\n{stamp(a)} --> {stamp(b)}\n{text}'
    for i, (a, b, text) in enumerate(subtitles, 1)) + '\n')
(work / 'timings.json').write_text(json.dumps({'duration':timeline,'chapters':chapters}, ensure_ascii=False, indent=2))
print(f'总时长 {timeline:.2f}s，输出 {output}', flush=True)
