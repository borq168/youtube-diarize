#!/usr/bin/env python3
"""
YouTube Video Transcript with Speaker Diarization using Gemini API

Features:
- Video clipping for long videos
- yt-dlp for accurate metadata
- Multiple API key rotation for rate limit handling
- Smart retry with exponential backoff

Usage:
    python youtube_transcript.py <youtube_url> [--output <output_file>] [--language <lang>]

Examples:
    python youtube_transcript.py "https://www.youtube.com/watch?v=xxxxx"
    python youtube_transcript.py "https://www.youtube.com/watch?v=xxxxx" --segment-minutes 10
"""

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    from google import genai
    from google.genai import types
except ImportError:
    print("Error: google-genai package not installed or outdated.")
    print("Please run: pip install -U google-genai")
    sys.exit(1)

# Load environment variables from .env file if python-dotenv is available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


class APIKeyRotator:
    """Manages multiple API keys with rotation on rate limit."""
    
    def __init__(self, api_keys: list[str]):
        self.api_keys = [k.strip() for k in api_keys if k.strip()]
        if not self.api_keys:
            raise ValueError("No valid API keys provided")
        self.current_index = 0
        self.exhausted_keys = set()  # Keys that hit rate limit
        self.exhausted_until = {}    # When each key can be used again
        
    @property
    def current_key(self) -> str:
        return self.api_keys[self.current_index]
    
    @property
    def total_keys(self) -> int:
        return len(self.api_keys)
    
    @property
    def available_keys(self) -> int:
        now = time.time()
        # Remove keys from exhausted if their cooldown has passed
        for key in list(self.exhausted_keys):
            if key in self.exhausted_until and now > self.exhausted_until[key]:
                self.exhausted_keys.discard(key)
        return self.total_keys - len(self.exhausted_keys)
    
    def mark_exhausted(self, retry_delay: float = 60.0):
        """Mark current key as exhausted and rotate to next."""
        key = self.current_key
        self.exhausted_keys.add(key)
        self.exhausted_until[key] = time.time() + retry_delay
        print(f"    Key #{self.current_index + 1} rate limited, cooldown {retry_delay:.0f}s")
        
    def rotate(self) -> bool:
        """
        Rotate to next available key.
        Returns True if rotation successful, False if all keys exhausted.
        """
        original_index = self.current_index
        now = time.time()
        
        for _ in range(self.total_keys):
            self.current_index = (self.current_index + 1) % self.total_keys
            key = self.current_key
            
            # Check if this key is available
            if key not in self.exhausted_keys:
                if self.current_index != original_index:
                    print(f"    Rotated to API key #{self.current_index + 1}/{self.total_keys}")
                return True
            
            # Check if cooldown has passed
            if key in self.exhausted_until and now > self.exhausted_until[key]:
                self.exhausted_keys.discard(key)
                print(f"    API key #{self.current_index + 1} cooldown ended, reusing")
                return True
        
        return False
    
    def get_min_wait_time(self) -> float:
        """Get minimum time to wait before any key becomes available."""
        if self.available_keys > 0:
            return 0
        
        now = time.time()
        min_wait = float('inf')
        for key, until in self.exhausted_until.items():
            wait = until - now
            if wait > 0:
                min_wait = min(min_wait, wait)
        
        return min_wait if min_wait != float('inf') else 60.0
    
    def create_client(self) -> genai.Client:
        """Create a new client with the current API key."""
        return genai.Client(api_key=self.current_key)


def get_api_keys(api_key_arg: str | None = None) -> list[str]:
    """
    Get API keys from various sources.
    
    Priority:
    1. Command line argument (comma-separated)
    2. GOOGLE_API_KEYS environment variable (comma-separated)
    3. GOOGLE_API_KEY environment variable (single key)
    4. GEMINI_API_KEY environment variable (single key)
    """
    keys = []
    
    if api_key_arg:
        keys = api_key_arg.split(',')
    elif os.getenv("GOOGLE_API_KEYS"):
        keys = os.getenv("GOOGLE_API_KEYS").split(',')
    elif os.getenv("GOOGLE_API_KEY"):
        keys = os.getenv("GOOGLE_API_KEY").split(',')
    elif os.getenv("GEMINI_API_KEY"):
        keys = os.getenv("GEMINI_API_KEY").split(',')
    
    # Clean up keys
    keys = [k.strip() for k in keys if k.strip()]
    
    if not keys:
        raise ValueError(
            "No API keys provided. Set GOOGLE_API_KEYS (comma-separated for multiple) "
            "or GOOGLE_API_KEY environment variable, or pass --api-key parameter."
        )
    
    return keys


def extract_video_id(url: str) -> str | None:
    """Extract YouTube video ID from various URL formats."""
    patterns = [
        r'(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/)([a-zA-Z0-9_-]{11})',
        r'(?:youtube\.com/shorts/)([a-zA-Z0-9_-]{11})',
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


def format_timestamp(seconds: int) -> str:
    """Convert seconds to MM:SS or HH:MM:SS format."""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def parse_retry_delay(error_message: str) -> float:
    """Extract retry delay from rate limit error message."""
    # Look for patterns like "retry in 31.099723245s" or "retryDelay': '31s'"
    patterns = [
        r'retry in (\d+(?:\.\d+)?)s',
        r"retryDelay['\"]?\s*:\s*['\"]?(\d+)s?",
    ]
    for pattern in patterns:
        match = re.search(pattern, str(error_message), re.IGNORECASE)
        if match:
            return float(match.group(1))
    return 60.0  # Default


def get_video_metadata_ytdlp(youtube_url: str, max_retries: int = 3) -> dict | None:
    """
    Use yt-dlp to get accurate video metadata with retry logic.
    
    Args:
        youtube_url: YouTube video URL
        max_retries: Maximum number of retry attempts (default: 3)
    
    Returns:
        dict with keys: title, duration_seconds, duration_minutes, uploader, description
        None if all retries fail
    """
    for attempt in range(1, max_retries + 1):
        try:
            if attempt > 1:
                print(f"  Retry {attempt}/{max_retries}...")
            
            result = subprocess.run(
                [
                    "yt-dlp",
                    "--no-download",
                    "--print", "%(title)s",
                    "--print", "%(duration)s",
                    "--print", "%(uploader)s",
                    "--print", "%(description).500s",
                    youtube_url
                ],
                capture_output=True,
                text=True,
                timeout=60  # Increased timeout
            )
            
            if result.returncode != 0:
                print(f"  yt-dlp warning: {result.stderr[:200]}")
                if attempt < max_retries:
                    time.sleep(2 ** attempt)  # Exponential backoff
                    continue
                return None
            
            lines = result.stdout.strip().split('\n')
            if len(lines) >= 2:
                title = lines[0].strip()
                duration_seconds = int(float(lines[1].strip()))
                uploader = lines[2].strip() if len(lines) > 2 else "Unknown"
                description = lines[3].strip() if len(lines) > 3 else ""
                
                return {
                    "title": title,
                    "duration_seconds": duration_seconds,
                    "duration_minutes": (duration_seconds + 59) // 60,  # Round up
                    "uploader": uploader,
                    "description": description[:500]
                }
            else:
                print(f"  yt-dlp returned unexpected output")
                if attempt < max_retries:
                    time.sleep(2 ** attempt)
                    continue
                    
        except FileNotFoundError:
            print("  ✗ yt-dlp not found. Install with: brew install yt-dlp")
            return None  # No point retrying if yt-dlp is not installed
        except subprocess.TimeoutExpired:
            print(f"  yt-dlp timeout (attempt {attempt}/{max_retries})")
            if attempt < max_retries:
                time.sleep(2 ** attempt)
                continue
        except Exception as e:
            print(f"  yt-dlp error: {e}")
            if attempt < max_retries:
                time.sleep(2 ** attempt)
                continue
    
    return None


def create_segment_prompt(
    start_time: str, 
    end_time: str, 
    segment_num: int, 
    total_segments: int,
    language: str = "auto",
    known_speakers: list[str] | None = None,
    video_title: str | None = None
) -> str:
    """Create the prompt for a specific video segment."""
    
    language_instruction = ""
    if language == "zh":
        language_instruction = "请用中文输出转录内容。"
    elif language == "en":
        language_instruction = "Please output the transcript in English."
    elif language == "auto":
        language_instruction = "保持原始语言输出，如果视频是中文就用中文，英文就用英文。"
    
    speaker_context = ""
    if known_speakers:
        speaker_context = f"\n已知说话人：{', '.join(known_speakers)}。请尽量使用这些名字标注。"
    
    title_context = ""
    if video_title:
        title_context = f"\n视频标题：{video_title}"
    
    prompt = f"""请转录这个视频片段的内容（这是第 {segment_num}/{total_segments} 段，时间范围 {start_time} - {end_time}）。{title_context}

要求：
1. 识别所有说话人，尽可能根据上下文推断他们的身份（如：主持人、嘉宾姓名等）{speaker_context}
2. 如果无法确定身份，使用 "Speaker 1", "Speaker 2" 等标注
3. 每段对话格式：**[说话人名字]**: 说话内容
4. 完整转录这个时间段内的所有对话，不要跳过或总结任何内容
5. 保留语气词、停顿（如：嗯、啊、呃）
6. 多人同时说话用 [同时] 标注

{language_instruction}

直接输出转录内容，不需要额外的格式或说明："""
    
    return prompt


def create_batch_transcription_prompt(
    segments: list[dict],
    language: str = "auto",
    known_speakers: list[str] | None = None,
    video_title: str | None = None
) -> str:
    """
    Create the prompt for batch transcription of multiple video segments.
    
    This prompt is designed to:
    1. Process all segments in a single request
    2. Maintain context continuity between segments
    3. Use consistent speaker identification across segments
    """
    
    language_instruction = ""
    if language == "zh":
        language_instruction = "请用中文输出转录内容。"
    elif language == "en":
        language_instruction = "Please output the transcript in English."
    elif language == "auto":
        language_instruction = "保持原始语言输出，如果视频是中文就用中文，英文就用英文。"
    
    speaker_context = ""
    if known_speakers:
        speaker_context = f"\n已知说话人：{', '.join(known_speakers)}。请在所有片段中统一使用这些名字标注。"
    
    title_context = ""
    if video_title:
        title_context = f"\n视频标题：{video_title}"
    
    # Build segment list description
    segment_list = "\n".join([
        f"- 片段 {i+1}: {seg['start_str']} - {seg['end_str']}"
        for i, seg in enumerate(segments)
    ])
    
    prompt = f"""请完整转录上面提供的所有视频片段。{title_context}

共有 {len(segments)} 个连续片段：
{segment_list}

转录要求：
1. 识别所有说话人，在所有片段中保持一致的说话人标注{speaker_context}
2. 如果无法确定身份，使用 "Speaker 1", "Speaker 2" 等标注，并在所有片段中保持一致
3. 每段对话格式：**[说话人名字]**: 说话内容
4. 完整转录每个片段的所有对话，不要跳过或总结
5. 保留语气词、停顿（如：嗯、啊、呃）
6. 多人同时说话用 [同时] 标注
7. 注意片段衔接：如果某句话跨越片段边界，请合理处理，避免重复或遗漏

{language_instruction}

输出格式要求：
- 每个片段用 "### 📍 [开始时间] - [结束时间]" 作为标题
- 片段之间用空行分隔
- 直接输出转录内容，不需要其他说明

请开始转录："""
    
    return prompt


def create_speaker_identification_prompt(language: str = "auto") -> str:
    """Create prompt to identify speakers from the first segment."""
    
    language_instruction = ""
    if language == "zh":
        language_instruction = "请用中文输出。"
    elif language == "en":
        language_instruction = "Please output in English."
    
    prompt = f"""请分析这段视频，识别所有出现的说话人。

尽可能根据以下线索推断说话人的身份和名字：
- 视频标题或描述中提到的人名
- 对话中的自我介绍
- 互相称呼
- 说话风格和角色（主持人、嘉宾等）

请以下列格式输出，每行一个人：
参与者: [人名1/身份1], [人名2/身份2], ...
类型: [访谈/演讲/对话/播客/其他]

{language_instruction}"""
    
    return prompt


def parse_speaker_info(response_text: str) -> dict:
    """Parse speaker info from Gemini response."""
    info = {
        "participants": [],
        "type": "Unknown"
    }
    
    if not response_text:
        return info
    
    lines = response_text.strip().split('\n')
    for line in lines:
        line = line.strip()
        if line.startswith('参与者:') or line.startswith('Participants:'):
            participants = line.split(':', 1)[1].strip()
            info['participants'] = [p.strip() for p in participants.split(',') if p.strip()]
        elif line.startswith('类型:') or line.startswith('Type:'):
            info['type'] = line.split(':', 1)[1].strip()
    
    return info


def generate_content_with_rotation(
    key_rotator: APIKeyRotator,
    model: str,
    contents: types.Content,
    max_retries_per_key: int = 2,
    base_delay: float = 2.0
) -> str | None:
    """
    Generate content with API key rotation and smart retry.
    
    - Rotates to next key on rate limit
    - Waits for cooldown if all keys exhausted
    - Retries with exponential backoff for other errors
    """
    total_attempts = 0
    max_total_attempts = key_rotator.total_keys * max_retries_per_key * 2
    
    while total_attempts < max_total_attempts:
        total_attempts += 1
        
        # Check if we need to wait for keys to become available
        if key_rotator.available_keys == 0:
            wait_time = key_rotator.get_min_wait_time()
            print(f"    All {key_rotator.total_keys} keys exhausted, waiting {wait_time:.0f}s...")
            time.sleep(wait_time + 1)
            # Try to rotate after waiting
            key_rotator.rotate()
        
        try:
            client = key_rotator.create_client()
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    thinking_config=types.ThinkingConfig(thinking_level="low")
                ),
            )
            
            # Check if response has text
            if response and response.text:
                return response.text.strip()
            
            # Empty response - might be content filtered
            print(f"    Attempt {total_attempts}: Empty response")
            if hasattr(response, 'candidates') and response.candidates:
                for candidate in response.candidates:
                    if hasattr(candidate, 'finish_reason'):
                        print(f"      Finish reason: {candidate.finish_reason}")
            
            # Try rotating to another key
            if not key_rotator.rotate():
                time.sleep(base_delay)
                
        except Exception as e:
            error_str = str(e)
            
            # Check if it's a rate limit error
            if '429' in error_str or 'RESOURCE_EXHAUSTED' in error_str:
                retry_delay = parse_retry_delay(error_str)
                key_rotator.mark_exhausted(retry_delay)
                
                # Try to rotate to another key
                if key_rotator.rotate():
                    continue  # Immediately try with new key
                else:
                    # All keys exhausted, wait for the shortest cooldown
                    wait_time = key_rotator.get_min_wait_time()
                    print(f"    All keys exhausted, waiting {wait_time:.0f}s...")
                    time.sleep(wait_time + 1)
                    key_rotator.rotate()
                    continue
            else:
                # Other error - retry with backoff
                print(f"    Attempt {total_attempts} error: {e}")
                time.sleep(base_delay * total_attempts)
    
    return None


def transcribe_youtube_video(
    youtube_url: str,
    api_keys: list[str],
    language: str = "auto",
    model_name: str = "gemini-3-flash-preview",
    segment_minutes: int = 15,
    video_duration_minutes: int | None = None
) -> tuple[str, dict]:
    """
    Transcribe a YouTube video with speaker diarization using Gemini API.
    
    Uses video clipping (start_offset/end_offset) for segmented transcription.
    Uses yt-dlp for accurate video metadata.
    Supports multiple API keys with rotation.
    
    Args:
        youtube_url: The YouTube video URL
        api_keys: List of Google API keys for rotation
        language: Output language ('auto', 'zh', 'en')
        model_name: Gemini model to use
        segment_minutes: Duration of each segment in minutes
        video_duration_minutes: Total video duration override (if known)
    
    Returns:
        Tuple of (markdown transcript, video info dict)
    """
    # Validate YouTube URL
    video_id = extract_video_id(youtube_url)
    if not video_id:
        raise ValueError(f"Invalid YouTube URL: {youtube_url}")
    
    print(f"Processing video: {youtube_url}")
    print(f"Video ID: {video_id}")
    print(f"Using model: {model_name}")
    print(f"Segment duration: {segment_minutes} minutes")
    print(f"API keys available: {len(api_keys)}")
    
    # Initialize key rotator
    key_rotator = APIKeyRotator(api_keys)
    model_path = f'models/{model_name}'
    
    # Step 1: Get video metadata using yt-dlp (more reliable)
    print("\n[1/N] Getting video metadata via yt-dlp...")
    video_info = {
        "title": "Unknown",
        "duration_minutes": video_duration_minutes or 60,
        "participants": [],
        "type": "Unknown",
        "uploader": "Unknown"
    }
    
    ytdlp_info = get_video_metadata_ytdlp(youtube_url)
    if ytdlp_info:
        video_info["title"] = ytdlp_info["title"]
        video_info["duration_minutes"] = ytdlp_info["duration_minutes"]
        video_info["uploader"] = ytdlp_info["uploader"]
        print(f"  ✓ Title: {video_info['title']}")
        print(f"  ✓ Duration: {video_info['duration_minutes']} minutes ({ytdlp_info['duration_seconds']} seconds)")
        print(f"  ✓ Uploader: {video_info['uploader']}")
    else:
        # Check if user provided duration override
        if not video_duration_minutes:
            print("  ✗ Could not get metadata via yt-dlp after all retries")
            print("\n❌ Cannot proceed without video duration.")
            print("   Please either:")
            print("   1. Check your network connection and try again")
            print("   2. Provide duration manually with -d flag, e.g.: -d 60 (for 60 minutes)")
            raise ValueError("Failed to get video metadata and no duration provided")
        else:
            print("  ⚠ Could not get metadata via yt-dlp, using user-provided duration")
    
    # Override with user-provided duration if specified
    if video_duration_minutes:
        video_info['duration_minutes'] = video_duration_minutes
        print(f"  Using user-specified duration: {video_duration_minutes} minutes")
    
    duration = video_info['duration_minutes']
    
    # Step 2: Identify speakers from first segment
    print("\n[2/N] Identifying speakers...")
    try:
        speaker_response = generate_content_with_rotation(
            key_rotator=key_rotator,
            model=model_path,
            contents=types.Content(
                parts=[
                    types.Part(
                        file_data=types.FileData(file_uri=youtube_url),
                        video_metadata=types.VideoMetadata(
                            start_offset='0s',
                            end_offset='120s'  # First 2 minutes
                        )
                    ),
                    types.Part(text=create_speaker_identification_prompt(language))
                ]
            )
        )
        
        if speaker_response:
            speaker_info = parse_speaker_info(speaker_response)
            video_info['participants'] = speaker_info['participants']
            video_info['type'] = speaker_info['type']
            print(f"  ✓ Participants: {', '.join(video_info['participants']) if video_info['participants'] else 'Unknown'}")
            print(f"  ✓ Type: {video_info['type']}")
        else:
            print("  ⚠ Could not identify speakers")
            
    except Exception as e:
        print(f"  ⚠ Speaker identification failed: {e}")
    
    # Step 3: Calculate segments (15 min each, max 10 segments)
    # For batch processing: use larger segments but limit to 10 max
    MAX_SEGMENTS = 10
    MIN_SEGMENT_MINUTES = 15
    
    # Calculate optimal segment size
    duration_seconds = duration * 60
    
    # First, try with the user-specified segment size
    segment_count = (duration + segment_minutes - 1) // segment_minutes
    
    # If too many segments, dynamically adjust segment size to exactly MAX_SEGMENTS
    # Example: 180 min video -> ceil(180/10) = 18 min segments -> exactly 10 segments
    if segment_count > MAX_SEGMENTS:
        # Use ceiling division to get the minimum segment length for MAX_SEGMENTS
        segment_minutes = math.ceil(duration / MAX_SEGMENTS)
        segment_count = MAX_SEGMENTS
        print(f"  Video is {duration} min, adjusted to {segment_minutes} min/segment × {segment_count} segments")
    
    segments = []
    for i in range(segment_count):
        start_sec = i * segment_minutes * 60
        end_sec = min((i + 1) * segment_minutes * 60, duration_seconds)
        segments.append({
            "start_sec": start_sec,
            "end_sec": end_sec,
            "start_str": format_timestamp(start_sec),
            "end_str": format_timestamp(end_sec)
        })
    
    print(f"\nWill process {len(segments)} segments of ~{segment_minutes} minutes each")
    
    # Step 4: Batch transcribe segments in chunks to avoid output token limits
    # Process 3 segments per batch to balance efficiency and reliability
    SEGMENTS_PER_BATCH = 3
    all_transcripts = []
    
    # Split segments into batches
    batches = [segments[i:i + SEGMENTS_PER_BATCH] for i in range(0, len(segments), SEGMENTS_PER_BATCH)]
    
    for batch_idx, batch in enumerate(batches):
        batch_num = batch_idx + 1
        batch_start = batch[0]['start_str']
        batch_end = batch[-1]['end_str']
        print(f"\n[{batch_num + 2}/{len(batches) + 2}] Batch {batch_num}/{len(batches)}: {batch_start} - {batch_end} ({len(batch)} segments)")
        
        # Build parts array for this batch
        parts = []
        for i, seg in enumerate(batch):
            # Add label for each segment
            global_seg_num = batch_idx * SEGMENTS_PER_BATCH + i + 1
            parts.append(types.Part(text=f"[片段 {global_seg_num}: {seg['start_str']} - {seg['end_str']}]"))
            # Add video segment with clipping
            parts.append(
                types.Part(
                    file_data=types.FileData(file_uri=youtube_url),
                    video_metadata=types.VideoMetadata(
                        start_offset=f"{seg['start_sec']}s",
                        end_offset=f"{seg['end_sec']}s"
                    )
                )
            )
        
        # Add the batch transcription prompt
        batch_prompt = create_batch_transcription_prompt(
            segments=batch,
            language=language,
            known_speakers=video_info.get('participants'),
            video_title=video_info.get('title')
        )
        parts.append(types.Part(text=batch_prompt))
        
        # Make the batch request
        transcript_response = generate_content_with_rotation(
            key_rotator=key_rotator,
            model=model_path,
            contents=types.Content(parts=parts)
        )
        
        if transcript_response:
            print(f"  ✓ Got {len(transcript_response)} characters")
            all_transcripts.append(transcript_response)
        else:
            print(f"  ✗ Batch transcription failed")
            # Create placeholder for failed batch
            failed_content = "\n\n".join([
                f"### 📍 {seg['start_str']} - {seg['end_str']}\n\n[转录失败：API返回空响应，请稍后重试]"
                for seg in batch
            ])
            all_transcripts.append(failed_content)
        
        # Small delay between batches
        if batch_idx < len(batches) - 1:
            time.sleep(2.0)
    
    # Combine all batch results
    transcript_content = "\n\n".join(all_transcripts)
    
    # Step 5: Build final transcript
    print("\nBuilding final transcript...")
    
    combined_transcript = f"""## 视频信息

- **标题**: {video_info['title']}
- **时长**: {video_info['duration_minutes']} 分钟
- **上传者**: {video_info.get('uploader', 'Unknown')}
- **参与者**: {', '.join(video_info['participants']) if video_info['participants'] else '未识别'}
- **类型**: {video_info['type']}

---

## 转录内容

{transcript_content}
"""
    
    return combined_transcript, video_info


def save_transcript(content: str, output_path: Path, video_url: str) -> None:
    """Save the transcript to a markdown file."""
    
    # Add metadata header
    header = f"""---
source: {video_url}
generated: {datetime.now().isoformat()}
tool: gemini-youtube-transcript
---

"""
    
    full_content = header + content
    
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(full_content, encoding="utf-8")
    print(f"\n✅ Transcript saved to: {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description="Generate speaker-diarized transcript from YouTube video using Gemini API"
    )
    parser.add_argument(
        "url",
        help="YouTube video URL"
    )
    parser.add_argument(
        "-o", "--output",
        help="Output file path (default: ./output/<video_title>.md)"
    )
    parser.add_argument(
        "-l", "--language",
        choices=["auto", "zh", "en"],
        default="auto",
        help="Output language (default: auto - keep original language)"
    )
    parser.add_argument(
        "--model",
        default="gemini-3-flash-preview",
        help="Gemini model to use (default: gemini-3-flash-preview)"
    )
    parser.add_argument(
        "--api-key",
        help="Google API key(s), comma-separated for multiple. Can also use GOOGLE_API_KEYS env var."
    )
    parser.add_argument(
        "-s", "--segment-minutes",
        type=int,
        default=15,
        help="Duration of each segment in minutes (default: 15, max 10 segments per video)"
    )
    parser.add_argument(
        "-d", "--duration",
        type=int,
        help="Video duration in minutes (overrides auto-detection)"
    )
    
    args = parser.parse_args()
    
    try:
        # Get API keys
        api_keys = get_api_keys(args.api_key)
        print(f"Loaded {len(api_keys)} API key(s)")
        
        # Generate transcript
        transcript, video_info = transcribe_youtube_video(
            youtube_url=args.url,
            api_keys=api_keys,
            language=args.language,
            model_name=args.model,
            segment_minutes=args.segment_minutes,
            video_duration_minutes=args.duration
        )
        
        # Determine output path
        if args.output:
            output_path = Path(args.output)
        else:
            video_id = extract_video_id(args.url)
            output_dir = Path(__file__).parent / "output"
            # Use video title if available, otherwise video ID
            safe_title = re.sub(r'[^\w\s-]', '', video_info.get('title', video_id))[:50]
            safe_title = safe_title.strip().replace(' ', '_') or video_id
            output_path = output_dir / f"{safe_title}.md"
        
        # Save transcript
        save_transcript(transcript, output_path, args.url)
        
        # Print summary
        successful = len([s for s in transcript.split('### 📍') if s.strip() and '转录失败' not in s])
        total = len([s for s in transcript.split('### 📍') if s.strip()])
        
        print(f"\n📊 Summary:")
        print(f"   Total characters: {len(transcript)}")
        print(f"   Segments: {successful}/{total} successful")
        
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
