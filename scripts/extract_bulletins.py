import json, re, hashlib, pathlib, urllib.parse, subprocess, tempfile
import requests, fitz
from bs4 import BeautifulSoup
CITIES="台北市 新北市 桃園市 台中市 台南市 高雄市 基隆市 新竹市 新竹縣 苗栗縣 彰化縣 南投縣 雲林縣 嘉義市 嘉義縣 屏東縣 宜蘭縣 花蓮縣 台東縣 澎湖縣 金門縣 連江縣".split()
NAMES="蔣萬安 李四川 張善政 何欣純 陳亭妃 賴瑞隆 謝國樑 高虹安 鄭朝方 鍾東錦 陳素月 許淑華 劉建國 王美惠 蔡易餘 周春米 林國漳 游淑貞 吳秀華 陳振中 陳玉珍 王忠銘".split()
INDEX="https://govtw.org/bulletins/2026"
def norm(s): return re.sub(r"\s+","",s).replace("臺","台")
def official(url):
    p=urllib.parse.urlsplit(url)
    return p.scheme=="https" and p.hostname in ("bulletin.cec.gov.tw","eebulletin.cec.gov.tw")
def discover(html):
    found={}
    for a in BeautifulSoup(html,"html.parser").select("a[href]"):
        url=urllib.parse.urljoin(INDEX,a["href"])
        if not official(url): continue
        label=norm(a.get_text()+urllib.parse.unquote(urllib.parse.urlsplit(url).path))
        for city in CITIES:
            if city+("市長" if city.endswith("市") else "縣長") in label and ".pdf" in url.lower():
                found.setdefault(city,set()).add(url)
    return found
def download(url):
    r=requests.get(url,timeout=90,allow_redirects=False)
    r.raise_for_status()
    if r.status_code!=200 or not r.content.startswith(b"%PDF-"): raise ValueError("Not a PDF")
    if len(r.content)>50_000_000: raise ValueError("PDF too large")
    return r.content
def extract(blob,name):
    pages=[]
    with fitz.open(stream=blob,filetype="pdf") as doc:
        for i,p in enumerate(doc):
            t=p.get_text(sort=True)
            method="text"
            if len(re.findall(r"[\u3400-\u9fff]",t))<30 or "\ufffd" in t:
                with tempfile.TemporaryDirectory() as d:
                    img=pathlib.Path(d)/"page.png"
                    p.get_pixmap(dpi=300).save(str(img))
                    t=subprocess.check_output(["tesseract",str(img),"stdout","-l","chi_tra+eng","--psm","11"],text=True,timeout=180)
                method="ocr"
            # A name match is only a page locator, never proof of column ownership.
            pages.append({"page":i+1,"method":method,"name_match":norm(name) in norm(t),"policy_heading":"政見" in norm(t),"text_length":len(t),"review_required":True})
    return pages
def main():
    r=requests.get(INDEX,timeout=60);r.raise_for_status()
    links=discover(r.text); results=[]
    for city,name in zip(CITIES,NAMES):
        row={"city":city,"expected_name":name,"status":"review_required"}
        try:
            urls=links.get(city,set())
            if len(urls)!=1: raise ValueError("Missing or ambiguous PDF link")
            url=next(iter(urls));row["source"]=url
            blob=download(url);row["sha256"]=hashlib.sha256(blob).hexdigest()
            row["pages"]=extract(blob,name)
            row["name_match"]=any(p["name_match"] for p in row["pages"])
        except Exception as e: row.update(status="error",error=str(e))
        results.append(row)
    pathlib.Path("output").mkdir(exist_ok=True)
    pathlib.Path("output/report.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    print("Downloaded:",sum("sha256" in r for r in results),"/",len(results))
    if any(r["status"]=="error" for r in results): raise SystemExit(1)
if __name__=="__main__": main()
