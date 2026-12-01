#!/usr/bin/env python3
"""
業種より細かい「テーマ」の自動分類（例: Software - Infrastructure → サイバーセキュリティ）

Yahoo（yfinance）の業種は約 150 区分しかなく、「インフラ・ソフトウェア」の中に
サイバーセキュリティもデータ基盤も入ってしまう。そこで会社の事業説明（英語）に出てくる
キーワードからテーマを付ける。

決め方
  - 業種ごとに使うテーマの一覧を決めておく（ソフトウェア / 製薬・バイオ / 医療機器）
  - 事業説明の中で「いちばん先に出てくる」キーワードのテーマを選ぶ
    （説明文は主力事業から書かれていることが多いため）
  - 冒頭の社名（"Palo Alto Networks, Inc." など）は除いてから探す
  - どれにも当たらなければテーマなし（空文字）。業種だけを表示する

機械的な分類なので、ときどき外れる。外れが多いテーマはキーワードを直す。
"""

import re

# ── テーマとキーワード（英語の事業説明に対する正規表現。小文字で照合） ──────────
SOFTWARE_THEMES = [
    ("サイバーセキュリティ", r"cyber ?security|cyber safety|zero[- ]trust|authentication|identity verification"
                          r"|fraud (?:prevention|detection)|cyber exposure|exposure management|remediate exposure"
                          r"|security,? (?:and )?compliance|enterprise security|\bcyber,|threat (?:detection|intelligence|protection|prevention)"
                          r"|identity (?:partner|security|governance|and access|management|platform|threat)"
                          r"|access management|privileged access|endpoint (?:security|protection|detection)"
                          r"|firewall|vulnerabilit|ddos|data security|security (?:platform|software|operations|analytics)"
                          r"|secure access|network security|cloud security|application security"),
    ("IoT・スマートホーム", r"internet of things|\biot\b|smart home|smart residential|connected (?:home|propert)"),
    ("広告・マーケティング", r"advertis|digital promotion|marketing (?:platform|cloud|automation|software|solutions)|performance marketing"
                          r"|customer engagement|ad tech|programmatic|martech"),
    ("フィンテック・決済", r"payment|fintech|financial technology|digital bank|banking (?:services|platform|app)"
                        r"|lending|money transfer|remittance|brokerage|credit card|buy now|lease-to-own"
                        r"|financial solutions"),
    ("データ・クラウド基盤", r"observability|database|data (?:platform|management|integration|protection|backup|infrastructure|resilience)"
                          r"|cloud (?:services|infrastructure|platform|computing|storage|content|communications)|content (?:delivery|management)"
                          r"|devops|software supply chain|software development|developer (?:platform|tools)|application performance"
                          r"|low-code|process automation|backup|storage|collaboration|domain name|internet infrastructure"),
    ("AI・データ分析", r"artificial intelligence|machine learning|\bai\b|analytics|data science"),
    ("業務SaaS", r"payroll|human capital|human resources|workforce|accounting|procurement|spend management|expense"
               r"|invoice|accounts payable|e-?signature|electronic signature|agreement|contract management|supply chain|warehouse"
               r"|logistics|enterprise resource planning|\berp\b|travel|legal|compliance|customer relationship"
               r"|\bcrm\b|field service|construction|property management|restaurant|hospitality|transit|transportation"
               r"|disclosure|regulatory|\btax\b"),
    ("ゲーム・3D", r"\bgame|gaming|real-time 3d|interactive entertainment|esports"),
    ("ヘルスケアIT", r"healthcare|health care|clinical|patient|pharmacy|life sciences"),
    ("教育", r"education technology|edtech|learning management|online learning|online education"),
    ("EC・小売", r"e-?commerce|online marketplace|retail(?:ers)? |merchants|marketplace"),
    ("通信・ネットワーク", r"\b5g\b|wireless|telecommunication|network(?:ing)? (?:equipment|infrastructure|solutions)|broadband"),
]

PHARMA_THEMES = [
    ("がん", r"oncolog|cancer|tumou?r|carcinoma|leukemia|lymphoma|myeloma|sarcoma|glioblastoma|melanoma"),
    ("免疫・炎症", r"immunolog|autoimmun|inflammat|atopic|psoriasis|lupus|bowel disease|colitis|crohn|rheumatoid"
                r"|allerg|celiac|alopecia|hidradenitis|myasthenia|immune-mediated|immune system"),
    ("神経・精神", r"neurolog|neuroscien|neurodegenerat|alzheimer|parkinson|epilep|seizure|schizophrenia|depress"
                r"|psychiatr|bipolar|\bpain\b|migraine|multiple sclerosis|amyotrophic|\bals\b|huntington|sleep"
                r"|narcolepsy|anxiety|ptsd|central nervous system|\bcns\b"),
    ("循環器・腎臓", r"cardio|cardiac|heart|hypertension|kidney|renal|pericarditis|atrial|cholesterol|lipid"),
    ("代謝・肥満", r"obesity|metabolic|diabetes|weight|glp-1|\bmash\b|\bnash\b|liver disease|fatty liver|steatohepatitis"),
    ("眼科", r"ophthalm|retina|macular|\beye\b|ocular|glaucoma"),
    ("感染症・ワクチン", r"vaccine|infectious|antivir|antibiotic|antibacterial|antifungal|\bhiv\b|hepatitis|covid|influenza"
                     r"|\brsv\b|syncytial|messenger rna|\bmrna\b"),
    ("消化器", r"gastrointestinal|digestive|\bgi\b"),
    ("希少疾患・遺伝子", r"rare disease|orphan|gene therapy|genetic (?:disease|disorder|medicine)|gene editing"
                     r"|duchenne|muscular dystrophy|cystic fibrosis|sickle cell|hemophilia|rare,"),
    ("内分泌", r"endocrin|hormone|thyroid|adrenal|cortisol|cushing|hypoglycemia"),
    ("皮膚", r"dermatolog|\bskin\b"),
    ("呼吸器", r"respiratory(?! syncytial)|pulmonary|\blung|\bcopd\b|asthma|cough"),
    ("動物用医薬品", r"animal health|veterinar|\bpets?\b"),
    ("ジェネリック・市販薬", r"generic|over-the-counter|self-care|consumer health|biosimilar"),
    ("創薬支援・ロイヤリティ", r"royalt|develops and licenses|licenses discovery|discovery (?:research )?technology"
                          r"|life science reagents|reagents"
                          r"|drug discovery platform|contract (?:development|manufacturing)"),
]

DEVICE_THEMES = [
    ("眼科", r"ophthalm|retina|macular|\beye\b|ocular|glaucoma|cataract|vision"),
    ("循環器", r"cardio|cardiac|heart|vascular|atrial|stent|hypertension|stroke"),
    ("整形外科・脊椎", r"orthop|spine|spinal|joint|\bbone\b|sacroiliac|\bknee|\bhip\b|musculoskeletal|anatomically"),
    ("神経", r"neuro|brain|epilep|seizure|\beeg\b|nerve"),
    ("糖尿病", r"diabetes|insulin|glucose"),
    ("手術・ロボット", r"surgical|surgery|robot|minimally invasive"),
    ("血液・輸血", r"\bblood|plasma|hemo|transfusion"),
    ("創傷・皮膚", r"wound|burn|\bskin\b|aesthetic"),
    ("がん治療機器", r"oncolog|cancer|tumou?r|radiation"),
    ("受託研究（CRO）", r"contract research|clinical (?:research|trial)|preclinical|non-?clinical|drug discovery"
                       r"|drug development services|research models"),
    ("診断・検査", r"diagnos|testing|\bassay|sequencing|laboratory|\blab\b|genomic|monitoring"),
    ("分析・研究機器", r"analytical|scientific instrument|precision instrument|life science tools|mass spectrometr"
                     r"|chromatograph|sample (?:exploration|management)|cell analysis"),
]

INDUSTRY_THEMES = {
    **dict.fromkeys(["Software - Infrastructure", "Software - Application", "Information Technology Services",
                     "Internet Content & Information", "Communication Equipment", "Computer Hardware",
                     "Electronic Gaming & Multimedia"], SOFTWARE_THEMES),
    **dict.fromkeys(["Biotechnology", "Drug Manufacturers - General",
                     "Drug Manufacturers - Specialty & Generic"], PHARMA_THEMES),
    **dict.fromkeys(["Medical Devices", "Medical Instruments & Supplies", "Diagnostics & Research"],
                    DEVICE_THEMES),
}

_COMPILED = {id(rules): [(name, re.compile(rx)) for name, rx in rules]
             for rules in (SOFTWARE_THEMES, PHARMA_THEMES, DEVICE_THEMES)}

# 冒頭の社名（"Palo Alto Networks, Inc." "Okta, Inc." など）。社名の単語でテーマが当たらないように除く
_NAME = re.compile(
    r"^.{0,80}?\b(?:inc|incorporated|corp|corporation|ltd|limited|plc|n\.v|s\.a|ag|se|co|company|holdings?|group"
    r"|technologies|therapeutics|pharmaceuticals|biosciences)\.?,?(?:\s*\([^)]*\))?\s"
    r"(?:,?\s*together with its subsidiaries,?\s*)?")


def classify(industry, summary) -> str:
    """業種と事業説明からテーマを返す。該当なしは空文字"""
    rules = INDUSTRY_THEMES.get(industry) if isinstance(industry, str) else None
    if not rules or not isinstance(summary, str) or not summary:
        return ""
    text = summary.lower()
    text = _NAME.sub("", text, count=1)
    best = None
    for name, rx in _COMPILED[id(rules)]:
        m = rx.search(text)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), name)
    return best[1] if best else ""
