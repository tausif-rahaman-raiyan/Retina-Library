#!/usr/bin/env python3
"""Upload 1-9 explicitly authorized direct-download media URLs to YouTube.
No LMS login, cookies, page crawling, hidden player extraction, or DRM bypass.
"""
import json, os, re, sys, tempfile
from pathlib import Path
from urllib.parse import urlparse
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

ROOT=Path(__file__).resolve().parents[1]
LIBRARY=ROOT/"data"/"library.json"
MAX_BYTES=int(os.getenv("MAX_VIDEO_BYTES",str(8*1024**3)))
SCOPE="https://www.googleapis.com/auth/youtube.upload"

def stop(msg):
    print("ERROR: "+msg,file=sys.stderr); raise SystemExit(1)

def validate(url,hosts):
    p=urlparse(url)
    if p.scheme!="https" or not p.hostname: stop("Only HTTPS URLs are accepted.")
    host=p.hostname.lower().rstrip(".")
    if not any(host==h or host.endswith("."+h) for h in hosts): stop("Host is not in SOURCE_ALLOWED_HOSTS.")
    if p.username or p.password or p.query: stop("Credential-bearing or query-token URLs are not accepted.")
    if not re.search(r"\.(mp4|m4v|mov|webm|mkv)$",p.path,re.I): stop("Use a direct media-file URL ending in mp4/m4v/mov/webm/mkv.")

def download(url,path):
    with requests.get(url,stream=True,timeout=(20,90),allow_redirects=False) as r:
        if r.is_redirect: stop("Redirects are disabled; use an approved direct file URL.")
        r.raise_for_status()
        size=int(r.headers.get("Content-Length","0") or 0)
        if size and size>MAX_BYTES: stop("File exceeds MAX_VIDEO_BYTES.")
        total=0
        with path.open("wb") as f:
            for chunk in r.iter_content(1024*1024):
                if chunk:
                    total+=len(chunk)
                    if total>MAX_BYTES: stop("File exceeded MAX_VIDEO_BYTES.")
                    f.write(chunk)
    if not path.stat().st_size: stop("Downloaded file is empty.")

def youtube():
    c=Credentials(None,refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
      token_uri="https://oauth2.googleapis.com/token",
      client_id=os.environ["YOUTUBE_CLIENT_ID"],
      client_secret=os.environ["YOUTUBE_CLIENT_SECRET"],scopes=[SCOPE])
    return build("youtube","v3",credentials=c,cache_discovery=False)

def upload(api,path,title,privacy,chapter):
    body={"snippet":{"title":title[:100],"description":chapter[:5000],"categoryId":"27"},
          "status":{"privacyStatus":privacy,"selfDeclaredMadeForKids":False}}
    media=MediaFileUpload(str(path),mimetype="video/*",chunksize=8*1024*1024,resumable=True)
    req=api.videos().insert(part="snippet,status",body=body,media_body=media)
    result=None
    while result is None: _,result=req.next_chunk()
    if not result or not result.get("id"): stop("YouTube returned no video ID.")
    return result["id"]

def main():
    try: rows=json.loads(os.environ["VIDEO_BATCH_JSON"])
    except Exception: stop("videos_json must be valid JSON.")
    if not isinstance(rows,list) or not 1<=len(rows)<=9: stop("Batch must contain 1-9 videos.")
    hosts={x.strip().lower() for x in os.getenv("SOURCE_ALLOWED_HOSTS","").split(",") if x.strip()}
    if not hosts: stop("Configure SOURCE_ALLOWED_HOSTS.")
    privacy=os.getenv("YOUTUBE_PRIVACY","private")
    if privacy not in ("private","unlisted","public"): stop("Invalid YOUTUBE_PRIVACY.")
    data=json.loads(LIBRARY.read_text(encoding="utf-8"))
    course=next((x for x in data["courses"] if x["id"]==os.environ["COURSE_ID"]),None)
    if not course: stop("Unknown course_id.")
    subject=next((x for x in course["subjects"] if x["id"]==os.environ["SUBJECT_ID"]),None)
    if not subject: stop("Unknown subject_id.")
    chapter_id=os.environ["CHAPTER_ID"]; chapter_title=os.environ["CHAPTER_TITLE"]
    chapter=next((x for x in subject.setdefault("chapters",[]) if x["id"]==chapter_id),None)
    if chapter is None:
        chapter={"id":chapter_id,"title":chapter_title,"videos":[],"pdfs":[]}
        subject["chapters"].append(chapter)
    api=youtube(); new=[]
    with tempfile.TemporaryDirectory(prefix="retina-upload-") as td:
        for i,row in enumerate(rows,1):
            title=str(row.get("title","")).strip(); url=str(row.get("url","")).strip()
            if not title or not url: stop("Every item requires title and url.")
            validate(url,hosts)
            ext=Path(urlparse(url).path).suffix.lower()
            path=Path(td)/("video-"+str(i)+ext)
            print("Downloading and uploading item "+str(i)+"/"+str(len(rows)))
            download(url,path)
            vid=upload(api,path,title,privacy,chapter_title)
            new.append({"title":title,"youtubeVideoId":vid,
                        "url":"https://www.youtube.com/watch?v="+vid,"privacy":privacy})
            print("Uploaded item "+str(i)+".")
    known={v.get("youtubeVideoId") for v in chapter.setdefault("videos",[])}
    chapter["videos"].extend(v for v in new if v["youtubeVideoId"] not in known)
    LIBRARY.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("SUCCESS: library.json updated with "+str(len(new))+" uploaded video(s).")

if __name__=="__main__": main()
