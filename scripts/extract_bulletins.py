import json, re, hashlib, pathlib, urllib.parse, subprocess, tempfile, csv, io
csv.field_size_limit(16 * 1024 * 1024)
import requests, pymupdf as fitz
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
def corrupt(t):
    return bool(re.search(r"[\x00-\x08\x0e-\x1f\ufffd\uac00-\ud7af]",t)) or len(re.findall(r"[\u3400-\u4dbf]",t))>max(5,len(t)*0.025)
def plausible(t):
    return len(norm(t))>=80 and not corrupt(t) and not any(k in norm(t) for k in ("投票所投票","選舉人圈選","不得攜帶行動電話","候選人聲明","出生年月日"))
def separate(blocks,name):
    # Candidate table headings delimit cells, not the narrow policy label.
    anchors=[b for b in blocks if re.fullmatch(r"\d*"+re.escape(norm(name)),norm(b["text"]))]
    headers=[b for b in blocks if all(k in norm(b["text"]) for k in ("姓名","學歷","經歷"))]
    headings=[b for b in blocks if norm(b["text"])=="政見"]
    if len(anchors)!=1: return []
    a=anchors[0]["bbox"]
    possible=[b for b in headers if b["bbox"][0]-60<=a[0]<=b["bbox"][2] and b["bbox"][1]<a[1]]
    if not possible: return []
    header=max(possible,key=lambda b:b["bbox"][1])["bbox"]
    left=header[0]-60
    right=header[2]+60
    peers=[b["bbox"][0] for b in headers if abs(b["bbox"][1]-header[1])<40 and b["bbox"][0]>header[0]]
    if peers: right=min(right,min(peers)-10)
    next_rows=[b["bbox"][1] for b in headers if b["bbox"][1]>a[1] and left<=b["bbox"][0]<right]
    bottom=min(next_rows,default=float("inf"))
    aligned=[b for b in headings if left<=b["bbox"][0]<right and a[1]<b["bbox"][1]<bottom]
    if not aligned: return []
    h=min(aligned,key=lambda b:b["bbox"][1])["bbox"]
    selected=[b for b in blocks if b["bbox"][1]>=h[1] and b["bbox"][3]<=bottom and b["bbox"][0]>=max(left,a[2]) and b["bbox"][0]<right and b["bbox"][2]<=right+80 and norm(b["text"])!="政見"]
    selected=[b for b in selected if not any(k in norm(b["text"]) for k in ("出生年月日","候選人聲明","推薦之政黨","基本資料","具結情形"))]
    if not selected: return []
    if not plausible(" ".join(b["text"] for b in selected)) and len(norm(name))>1: return []
    return [{"heading_bbox":h,"name_bbox":a,"status":"review_required","blocks":selected,"method":"table_header_geometry"}]
def crop_cell_ocr(p, bbox):
    # Clip to the detected cell; never expand into adjacent candidates.
    rect=fitz.Rect(bbox) & p.rect
    if rect.is_empty or rect.width<5 or rect.height<5:
        raise ValueError("Invalid cell rectangle")
    with tempfile.TemporaryDirectory() as d:
        img=pathlib.Path(d)/"cell.png"
        p.get_pixmap(dpi=300,clip=rect,alpha=False).save(str(img))
        return subprocess.check_output(["tesseract",str(img),"stdout","-l","chi_tra+eng","--psm","6"],text=True,timeout=90).strip()
def candidate_anchor(text,name):
    t=norm(text)
    t=re.sub(r"號次[·・．.]?姓名|基本資料","",t)
    return bool(re.fullmatch(r"[·・．.]*\d*"+re.escape(norm(name))+r"\d*",t))

def headed_policy_cells(cells, anchor, table_bbox):
    # Explicit policy heading plus a contiguous wide body in the same panel.
    a=fitz.Rect(anchor["bbox"])
    panel=fitz.Rect(table_bbox)
    wide=[c for c in cells if abs(c["bbox"][0]-a.x1)<=3
          and abs(c["bbox"][2]-panel.x1)<=3 and c["bbox"][1]>=a.y0
          and c["bbox"][3]<=panel.y1+1]
    heads=[c for c in wide if "政見" in norm(c["text"]) and
           c["bbox"][3]-c["bbox"][1]<40]
    bodies=[c for c in wide if c["bbox"][3]-c["bbox"][1]>=40 and
            any(abs(h["bbox"][3]-c["bbox"][1])<=3 for h in heads)]
    return bodies if len(bodies)==1 else []

def geometry_regression():
    cells=[{"bbox":[0,0,100,150],"text":"號次姓名\\n基本資料\\n1\\n王忠銘"},
           {"bbox":[100,100,400,120],"text":"政見"},
           {"bbox":[100,120,400,300],"text":"政見"},
           {"bbox":[400,120,700,300],"text":"其他候選人"}]
    assert candidate_anchor(cells[0]["text"].replace("\\n","\n"),"王忠銘")
    assert candidate_anchor("·王美惠4","王美惠")
    assert not candidate_anchor("支持王美惠","王美惠")
    assert not candidate_anchor("張善政\n2\n一、軌道齊發，城市再造".replace("\n", " "), "張善政")
    assert not plausible("")
    assert headed_policy_cells(cells,cells[0],[0,0,400,300])==[cells[2]]
    assert not headed_policy_cells(cells[:1]+cells[2:],cells[0],[0,0,400,300])

    # A nonempty but unusable line table must not suppress text detection.
    class EmptyTable:
        cells=[]
        bbox=(0,0,400,300)
    class Tables:
        tables=[EmptyTable()]
    class Page:
        rect=(0,0,400,300)
        def find_tables(self,**kwargs):
            return Tables()
    probe=layout_probe(Page(),{},"王忠銘")
    assert [a["strategy"] for a in probe["strategy_attempts"]]==["lines","text"]
    assert not probe["regions"]
    header="block_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    assert parse_ocr_tsv(header+"1\t1\t1\t0\t0\t10\t10\t90\n")==[]
    assert parse_ocr_tsv(header+"1\t1\t1\t0\t0\t10\t10\t90\t政見\n")[0]["text"]=="政見"
    try:
        parse_ocr_tsv(header+"1\t1\t1\tbad\t0\t10\t10\t90\t政見\n")
    except ValueError:
        pass
    else:
        raise AssertionError("Malformed OCR coordinates accepted")

def probe_table_strategy(p,name,result,strategy):
    tables=p.find_tables(use_layout=False, **({"strategy":"text"} if strategy=="text" else {}))
    result["detection_strategy"]=strategy+"_without_layout_gate"
    for table in tables.tables:
        cells=[]
        for cell in table.cells:
            if not cell: continue
            rect=fitz.Rect(cell)
            text=p.get_textbox(rect)
            cells.append({"bbox":list(rect),"text":text})
        result["tables"].append({"bbox":list(table.bbox),"cells":cells})
        anchors=[c for c in cells if candidate_anchor(c["text"],name)]
        if len(anchors)!=1: continue
        a=fitz.Rect(anchors[0]["bbox"])
        policies=[]
        for cell in cells:
            b=fitz.Rect(cell["bbox"])
            t=cell["text"].strip()
            if b.x0<a.x1-2 or b.y1<=a.y0 or b.y0<a.y0: continue
            if b.width<0.45*(table.bbox[2]-table.bbox[0]) or b.height<40: continue
            if not plausible(re.sub(r"^政\s*見","",t)): continue
            if not re.search(r"(?:^|\n)\s*[一二三四五六七八九十]+[、.．]",t): continue
            if any(k in norm(t) for k in ("號次姓名","學歷","經歷","基本資料")): continue
            policies.append(cell)
        if not policies:
            policies=headed_policy_cells(cells,anchors[0],table.bbox)
        if len(policies)==1:
            cell=policies[0]
            cell["native_text"]=cell["text"]
            try:
                cell["crop_ocr_text"]=crop_cell_ocr(p,cell["bbox"])
                cell["crop_ocr_status"]="review_required" if plausible(cell["crop_ocr_text"]) else "implausible"  # not content verification
            except (subprocess.SubprocessError,OSError,ValueError) as e:
                cell["crop_ocr_status"]="error"
                cell["crop_ocr_error"]=str(e)
            result["regions"].append({"method":"table_candidate_panel","status":"review_required","name_bbox":list(a),"blocks":policies})

def layout_probe(p,profile,name):
    result={"strategy":profile.get("strategy"),"review_required":True,"tables":[],"regions":[],"strategy_attempts":[]}
    for strategy in ("lines","text"):
        attempt={"tables":[],"regions":[]}
        try:
            probe_table_strategy(p,name,attempt,strategy)
        except Exception as e:
            attempt["table_error"]=str(e)
            attempt["regions"]=[]
        result["strategy_attempts"].append({"strategy":strategy,"tables":len(attempt["tables"]),"regions":len(attempt["regions"]),"error":attempt.get("table_error")})
        result["tables"].extend(attempt["tables"])
        result["detection_strategy"]=strategy+"_without_layout_gate"
        if len(attempt["regions"])==1:
            result["regions"]=attempt["regions"]
            break
        if len(attempt["regions"])>1:
            result["table_error"]="ambiguous candidate regions"
            break
    result["page_bbox"]=list(p.rect)
    return result

def parse_ocr_tsv(raw):
    grouped={}
    for w in csv.DictReader(io.StringIO(raw),delimiter="\t",quoting=csv.QUOTE_NONE):
        text=(w.get("text") or "").strip()
        if not text: continue
        try:
            x,y,ww,hh=[int(w[k])*72/300 for k in ("left","top","width","height")]
            key=tuple(w[k] for k in ("block_num","par_num","line_num"))
            confidence=float(w["conf"])
            if any(k is None or not k.isdigit() for k in key) or min(x,y)<0 or min(ww,hh)<=0 or not 0<=confidence<=100:
                raise ValueError("Invalid OCR word geometry")
        except (KeyError,TypeError,ValueError) as e:
            raise ValueError("Malformed OCR TSV word") from e
        grouped.setdefault(key,[]).append({"bbox":[x,y,x+ww,y+hh],"text":text,"confidence":confidence})
    blocks=[]
    for words in grouped.values():
        boxes=[w["bbox"] for w in words]
        blocks.append({"bbox":[min(b[0] for b in boxes),min(b[1] for b in boxes),max(b[2] for b in boxes),max(b[3] for b in boxes)],"text":" ".join(w["text"] for w in words),"confidence":sum(w["confidence"] for w in words)/len(words)})
    return blocks

def extract(blob,name,profile=None):
    pages=[]
    with fitz.open(stream=blob,filetype="pdf") as doc:
        for i,p in enumerate(doc):
            t=p.get_text(sort=True)
            method="text"
            blocks=[{"bbox":list(b[:4]),"text":b[4]} for b in p.get_text("blocks") if b[6]==0]
            native_text=t
            native_blocks=blocks
            if len(re.findall(r"[\u3400-\u9fff]",t))<30 or corrupt(t) or (i==0 and not separate(blocks,name)):
                try:
                    with tempfile.TemporaryDirectory() as d:
                        img=pathlib.Path(d)/"page.png"
                        p.get_pixmap(dpi=300).save(str(img))
                        raw=subprocess.check_output(["tesseract",str(img),"stdout","-l","chi_tra+eng","--psm","11","tsv"],text=True,timeout=180)
                        blocks=parse_ocr_tsv(raw)
                        t=" ".join(b["text"] for b in blocks)
                    method="ocr"
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError, ValueError, csv.Error) as e:
                    print("OCR_ERROR",name,i+1,type(e).__name__,str(e),flush=True)
                    t,blocks,method=native_text,native_blocks,"text_ocr_failed"

            # A name match is only a page locator, never proof of column ownership.
            regions=separate(blocks,name)
            if not regions and method=="text" and norm(name) in norm(t):
                lines=[{"bbox":list(line["bbox"]),"text":"".join(s["text"] for s in line["spans"])} for block in p.get_text("dict",flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"] if block["type"]==0 for line in block["lines"]]
                regions=separate(lines,name)
            probe=layout_probe(p,profile,name) if profile and i+1==profile["page"] else None
            if probe and probe["regions"]: regions=probe["regions"]
            if not regions:
                regions=separate(native_blocks,name)
                for region in regions: region["method"]="native_geometry_fallback"
            pages.append({"page":i+1,"method":method,"name_match":norm(name) in norm(t) or norm(name) in norm(native_text),"policy_heading":"政見" in norm(t),"text_length":len(t),"text":t,"native_text":native_text,"native_blocks":native_blocks,"blocks":blocks,"candidate_regions":regions,"layout_probe":probe,"review_required":True})
    return pages
def main():
    geometry_regression()
    r=requests.get(INDEX,timeout=60);r.raise_for_status()
    links=discover(r.text); results=[]
    profile_path=pathlib.Path("data/bulletins/layout_profiles.json")
    profiles={p["city"]:p for p in json.loads(profile_path.read_text(encoding="utf-8"))} if profile_path.exists() else {}
    for city,name in zip(CITIES,NAMES):
        row={"city":city,"expected_name":name,"status":"review_required"}
        try:
            urls=links.get(city,set())
            if len(urls)!=1: raise ValueError("Missing or ambiguous PDF link")
            url=next(iter(urls));row["source"]=url
            blob=download(url);row["sha256"]=hashlib.sha256(blob).hexdigest()
            profile=profiles.get(city)
            if profile and profile["sha256"]!=row["sha256"]:
                row["layout_profile_status"]="sha256_mismatch"
                profile=None
            else:
                row["layout_profile_status"]="matched" if profile else "missing"
            row["pages"]=extract(blob,name,profile)
            row["name_match"]=any(p["name_match"] for p in row["pages"])
        except Exception as e:
            row.update(status="error",error=str(e))
            print("ERROR",city,type(e).__name__,str(e),flush=True)
        results.append(row)
    pathlib.Path("output").mkdir(exist_ok=True)
    pathlib.Path("output/report.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    assert len(results)==22 and len({r["city"] for r in results})==22
    for row in results:
        for page in row.get("pages",[]):
            assert "text" in page and "blocks" in page and page["review_required"]
    print("Candidate regions:",sum(len(p["candidate_regions"]) for r in results for p in r.get("pages",[])))
    print("Cities with plausible clipped OCR:",sum(any(b.get("crop_ocr_status")=="review_required" for p in r.get("pages",[]) for region in p["candidate_regions"] for b in region["blocks"]) for r in results),"/",len(results))
    print("Downloaded:",sum("sha256" in r for r in results),"/",len(results))
    if any(r["status"]=="error" for r in results): raise SystemExit(1)
if __name__=="__main__": main()
