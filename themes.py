#!/usr/bin/env python3
"""
業種より細かい「テーマ」の自動分類（例: Software - Infrastructure → サイバーセキュリティ）

Yahoo（yfinance）の業種は約 150 区分しかなく、「インフラ・ソフトウェア」の中に
サイバーセキュリティもデータ基盤も入ってしまう。そこで会社の事業説明（英語）に出てくる
キーワードからテーマを付ける。

決め方
  - 業種ごとに使うテーマの一覧を決めておく（ソフトウェア / 製薬・バイオ / 医療機器 / 半導体・ハードウェア /
    電機・機械・電力 / 航空・防衛 / 金融 / 医療サービス / メディア・レジャー / 消費・小売 / エネルギー・素材 /
    運輸・産業サービス / 保険 / 不動産）。地方銀行・SPAC は説明がどこも同じなので対象外
  - 事業説明の中で「いちばん先に出てくる」キーワードのテーマを選ぶ
    （説明文は主力事業から書かれていることが多いため）
  - ソフトウェア・製薬・医療機器以外は、キーワードの出てくる回数がいちばん多いテーマを選ぶ（COUNT_MODE）
  - 小売の店の形・医療保険（LEAD）は、回数が少なくても先に選ぶ
  - 原子力・暗号資産など注目されやすいテーマ（PRIORITY）は、説明の後半に出てきても優先する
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

# 半導体・電子部品・ハードウェア・通信機器
HARDWARE_THEMES = [
    ("半導体製造装置・材料", r"wafer|semiconductor (?:equipment|manufacturing|capital equipment|process|materials|fabrication)"
                          r"|deposition|\betch|lithograph|metrology|photomask|probe card|chip manufactur|fabs?\b"),
    ("AI・データセンター", r"artificial intelligence|\bai\b|data cent|accelerated computing|\bgpus?\b|hyperscale"
                        r"|high-performance computing|\bhpc\b|servers?\b|supercomput"),
    ("メモリ・ストレージ", r"memory|\bdram|\bnand|flash|storage|hard disk|solid[- ]state drive"),
    ("光通信", r"optical|photonic|\blasers?\b|fiber|transceiver"),
    ("ネットワーク・無線", r"ethernet|networking|switch|router|wireless|\brf\b|radio frequency|\b5g\b|wi-?fi|bluetooth"
                       r"|connectivity|satellite|broadband|telecommunication"),
    ("アナログ・電源", r"analog|power (?:management|semiconductor|conversion|supply|supplies|devices|electronics)"
                    r"|silicon carbide|gallium nitride|mixed-signal|microcontroller"),
    ("車載・EV", r"automotive|electric vehicle|\bevs?\b"),
    ("センサー・計測", r"sensors?\b|test and measurement|measurement|instrument|imaging|lidar|radar"),
    ("PC・スマホ・家電", r"smartphone|personal computer|\bpcs?\b|consumer electronics|mobile (?:phone|device)|tablet|printer"),
    ("量子コンピュータ", r"quantum comput|quantum process|quantum annealing|qubit"),
]

# 電機・機械・建設・電力（データセンター向けの電力・冷却や原子力など）
ENERGY_INFRA_THEMES = [
    ("原子力・ウラン", r"nuclear|uranium|small modular reactor|\bsmrs?\b|fission|fusion energy"),
    ("データセンター電力・冷却", r"data cent|thermal management|liquid cooling|cooling|critical (?:power|infrastructure|digital)"
                              r"|uninterruptible|backup power"),
    ("電力網・電気設備", r"transmission|\bgrid\b|substation|transformer|switchgear|power delivery|electrical infrastructure"
                      r"|utility (?:infrastructure|services)|electric utilit|power management|power distribution"
                      r"|power quality|electrical (?:and industrial )?(?:components|equipment|products|systems)"),
    ("再エネ・蓄電池", r"solar|renewable|wind (?:energy|power|turbine)|photovoltaic|energy storage|batter"),
    ("水素・燃料電池", r"hydrogen|fuel cell|electrolyz"),
    ("発電・ガスタービン", r"power generation|gas turbine|generators?\b|independent power|natural gas[- ]fired"),
    ("ロボット・自動化", r"robot|automation|motion control|machine vision"),
    ("水・ポンプ・バルブ", r"\bwater\b|wastewater|pumps?\b|valves?\b|flow control"),
    ("空調・建材", r"\bhvac|heating|air conditioning|ventilation|roofing|insulation|windows|doors|building products"),
    ("建設・インフラ工事", r"infrastructure|construction|engineering (?:and|services)|civil|highway|bridges?\b"),
]

# 航空・防衛
AERO_THEMES = [
    ("eVTOL・空飛ぶクルマ", r"evtol|electric vertical|air taxi|advanced air mobility"),
    ("ドローン・無人機", r"drones?\b|unmanned|uncrewed|\buas\b|counter-uas|loitering munition"),
    ("宇宙・衛星", r"\bspace|satellite|launch vehicle|orbit|rocket|lunar"),
    ("防衛", r"defen[cs]e|military|missile|munition|armed forces|national security|warfighter|department of war"),
    ("航空機・部品", r"aircraft|aerospace|aviation|airline|jet engine|airframe|aftermarket"),
]

# 金融（証券・取引所・資産運用・クレジット）
FINANCE_THEMES = [
    ("暗号資産", r"crypto|bitcoin|digital assets?|blockchain|stablecoin|ethereum"),
    ("オンライン証券・取引", r"brokerage|trading platform|online trading|retail investors|prediction market|investing app"),
    ("取引所・指数・データ", r"exchanges?\b|\bindex|indices|market data|credit ratings|benchmarks"),
    ("決済・カード", r"payment|credit cards?|debit cards?|card (?:issuer|network)"),
    ("消費者ローン", r"consumer (?:loans?|lending|finance)|personal loans?|installment|auto loans?|lending"),
    ("資産運用・PE", r"asset management|investment management|wealth|private equity|private credit|alternative asset"
                   r"|business development company"),
]

# 医療サービス（病院・介護・医療保険・医療IT・医薬品流通）
HEALTH_SERVICE_THEMES = [
    ("在宅医療・介護", r"home health|hospice|home care|home-based|personal care services|senior living|skilled nursing"
                     r"|assisted living|post-acute|long-term care"),
    ("行動医療・依存症", r"behavioral health|mental health|psychiatric|addiction|substance use|autism|eating disorder"),
    ("透析・腎臓", r"dialysis|kidney|renal"),
    ("病院・外来手術", r"hospitals?\b|acute care|ambulatory|surgical (?:facilit|center|hospital)|surgery centers?"
                     r"|emergency (?:room|department)|physician"),
    ("医療保険・メディケア", r"medicare|medicaid|health (?:plans?|insurance|benefits?)|managed care|value-based care|unitedhealthcare"),
    ("医療IT・データ", r"electronic health record|revenue cycle|telehealth|virtual care|telemedicine"
                     r"|health(?:care)? (?:data|analytics|technology|information|it\b)|software|cloud|digital health"),
    ("検査・画像診断", r"laborator|diagnostic imaging|radiology|\bimaging|\bmri\b|testing"),
    ("薬局・医薬品流通", r"pharmac(?:y|ies)|pharmaceutical (?:distribution|wholesale)|drug distribution|specialty pharmac"
                       r"|medical (?:supplies|products) distribution|distribut"),
    ("歯科・眼科・動物病院", r"dental|dentist|orthodont|vision|optical|veterinar|animal"),
    ("不妊治療・女性医療", r"fertility|women's health|maternal|obstetric"),
]

# メディア・娯楽・レジャー・旅行・教育・通信
LEISURE_THEMES = [
    ("スポーツベッティング・カジノ", r"sports (?:betting|wagering)|sportsbook|igaming|online (?:gaming|casino|betting)"
                                  r"|casino|wager|lotter|slot machine|gaming (?:machines|equipment|properties)"),
    ("ゲーム・eスポーツ", r"video games?|game (?:developer|publisher|studio)|esports|interactive entertainment|mobile games?"),
    ("動画・音楽・配信", r"streaming|music|recorded|film|movie|television|\btv\b|podcast|studios?\b|content|theat(?:re|er)s|cinema"),
    ("ライブ・スポーツ興行", r"live (?:events?|entertainment|music)|concert|ticketing|sports (?:teams?|leagues?|entertainment)"
                          r"|venues?|theme parks?|amusement|stadium|arena|sports franchises?|professional sports"),
    ("ホテル・旅行・クルーズ", r"hotels?\b|resorts?\b|cruise|vacation|travel|lodging|booking|timeshare|airline tickets|stays|accommodations"),
    ("フィットネス・健康", r"fitness|gyms?\b|wellness|exercise|connected fitness"),
    ("アウトドア・レジャー用品", r"boats?\b|marine|recreational vehicles?|\brvs?\b|powersports|golf|outdoor|bicycl|firearm"
                              r"|ammunition|camping|fishing|hunting|pools?\b|motorcycles?"),
    ("おもちゃ・コレクション", r"\btoys?\b|collectibles|trading cards|puzzles|board games|action figures"),
    ("教育", r"education|schools?\b|universit|college|tutoring|learning|student|curriculum|training (?:programs|services|courses)"),
    ("広告・マーケティング", r"advertis|marketing|public relations|brand (?:strategy|experience)|media buying"),
    ("新聞・出版・放送", r"publishing|newspaper|magazine|broadcast|radio stations?|television stations?|\bbooks\b"),
    ("通信・光回線", r"wireless|broadband|fiber|cable|telecommunication|mobile (?:network|service)|internet service"),
    ("衛星通信", r"satellite"),
    ("広告看板", r"billboards?|outdoor advertising|advertising (?:displays|structures)"),
    ("葬祭・生活サービス", r"funeral|cemeter|death care|dry clean|laundry|pest control|wedding"),
]

# 消費財・小売・外食・自動車・住宅
CONSUMER_THEMES = [
    ("外食・カフェ", r"restaurants?\b|dining|cafe|coffee|pizza|burgers?\b|chicken|fast[- ]casual|quick[- ]service"
                   r"|drive-thru|franchis"),
    ("農産物・穀物", r"grains?\b|oilseeds|\bcorn\b|soybean|wheat|agricultur|citrus|avocado|lemons|fresh produce"),
    ("美容・化粧品", r"beauty|cosmetic|skin ?care|fragrance|salon|hair|makeup|nail"),
    ("日用品", r"diapers?|tissue|paper towels?|personal care|household (?:products|cleaning)|laundry|detergent"
            r"|feminine|toothpaste|oral care|razors?|baking soda|batteries"),
    ("サプリ・健康食品", r"nutrition|supplement|vitamin|protein|wellness|weight management|better-for-you|plant-based"),
    ("ペット", r"\bpets?\b|pet (?:food|care|products)|\bdogs?\b|\bcats?\b|veterinar"),
    ("高級品・宝飾", r"luxury|jewel|watches|diamond|premium brands?|designer"),
    ("スポーツ・アパレル", r"athletic|sportswear|activewear|sneakers?|running|performance apparel|sporting goods"),
    ("アパレル・靴", r"apparel|clothing|fashion|footwear|shoes|boots|denim|accessories"),
    ("飲料・お酒", r"beverage|energy drinks?|soft drinks?|\bsoda|bottled water|\bjuice|\btea\b|beer|spirits|wine|whiskey"
                 r"|tequila|vodka|alcohol"),
    ("食品・お菓子", r"food|snack|meat|poultry|dairy|bakery|frozen|candy|chocolate|confection|cereal|sauces?\b"),
    ("たばこ・大麻", r"tobacco|cigar|nicotine|vapor|vaping|cannabis|hemp|smokeless"),
    ("ディスカウント・量販", r"discount stores?|off-price|warehouse clubs?|dollar stores?|value retail|membership(?:-only)? warehouse"
                        r"|treasure hunt|supercenters?|variety stores?|general merchandise retailer"),
    ("スーパー", r"supermarkets?|grocery stores?|food (?:and drug )?(?:stores|retailer)|natural foods? stores?"),
    ("家電・ゲーム販売", r"consumer electronics|video games?|\bgames\b|gaming|computing|mobile phones?|smart home"),
    ("コンビニ・ガソリンスタンド", r"convenience stores?|fuel stations?|gas stations?|gasoline|motor fuel"),
    ("EC・ネット通販", r"e-?commerce|online (?:retail|marketplace|stores?|shopping|grocery)|digital marketplace|direct-to-consumer"
                     r"|grocery delivery|online and physical stores"),
    ("住宅・リフォーム", r"homebuild|single-family homes?|residential (?:construction|homes)|home improvement|remodel|\bnew homes|manufactured homes?"
                       r"|furniture|mattress|flooring|cabinet|kitchen|bath|appliances?|home furnishing|décor|decor"
                       r"|modular homes?|park model"),
    ("EV・電池", r"electric vehicles?|\bevs?\b|batter|charging"),
    ("自動車・部品", r"automotive|vehicles?\b|aftermarket|tires?\b|dealerships?|auto parts|collision|car wash|trucks?\b"),
    ("アウトドア・レジャー用品", LEISURE_THEMES[6][1]),
    ("包装・容器", r"packaging|containers?\b|cans?\b|bottles?\b|labels?\b|cartons?"),
]

# エネルギー・素材（石油ガス・鉱業・化学）
RESOURCE_THEMES = [
    ("原子力・ウラン", ENERGY_INFRA_THEMES[0][1]),
    ("タンカー", r"tankers?\b|vlccs?|suezmax|aframax|product carriers?"),
    ("LNG・天然ガス", r"liquefied natural gas|\blng\b|natural gas|natural gas liquids|\bngls?\b"),
    ("油田サービス", r"oilfield services?|hydraulic fracturing|\bfrac\b|well (?:services|completion|intervention)"
                   r"|completions?\b|coiled tubing|wireline|cementing|artificial lift|compression services"),
    ("原油", r"crude oil|\boil\b|petroleum|permian|bakken|eagle ford"),
    ("海洋・掘削", r"offshore|drilling|\brigs?\b|subsea|deepwater"),
    ("パイプライン・貯蔵", r"pipelines?|gathering|storage|terminals?|midstream|transportation"),
    ("精製・燃料販売", r"refiner|gasoline|diesel|jet fuel|fuels? (?:distribution|marketing)|convenience stores?|asphalt"),
    ("バイオ燃料・低炭素", r"renewable (?:diesel|fuels?|natural gas)|biofuel|ethanol|carbon capture|sustainable aviation"
                        r"|biodiesel|low-carbon"),
    ("石炭", r"\bcoal\b|metallurgical|met coal"),
    ("金・銀", r"\bgold\b|silver|precious metals?|platinum|palladium"),
    ("銅", r"copper|molybdenum|zinc"),
    ("レアアース・重要鉱物", r"rare earth|lithium|critical minerals?|cobalt|nickel|graphite|antimony|tungsten|vanadium"
                          r"|magnet|gallium|germanium"),
    ("鉄鋼・アルミ", r"steel|alumin|scrap|metals? recycl|iron ore|stainless"),
    ("農業・肥料", r"fertiliz|nitrogen fertiliz|potash|phosphate|crop|seeds?\b|agricultur|\bfarm"),
    ("産業ガス", r"industrial gases|atmospheric gases|\boxygen|\bargon|helium|\bhydrogen"),
    ("基礎化学品", r"methanol|ammonia|chlor|caustic soda|petrochemical|ethylene|propylene|titanium dioxide"),
    ("衛生・水処理", r"hygiene|sanitation|cleaning|water treatment|infection prevention|pest elimination"),
    ("建材・セメント", r"\bcement\b|aggregates|concrete|lumber|wood|timber|building materials|gypsum|asphalt"),
    ("包装・容器", CONSUMER_THEMES[-1][1]),
    ("半導体・電子材料", r"semiconductor|electronic materials|electronics|specialty gases|wafer|chip"),
    ("塗料・特殊化学", r"coatings|paints?\b|adhesive|additive|catalyst|specialty chemical|lubricant|sealant|polymer"
                     r"|resin|pigment|flavors?|silicone"),
    ("紙・パルプ", r"\bpaper|pulp|tissue"),
]

# 運輸・産業サービス（海運・物流・鉄道・航空・人材・警備・廃棄物）
SERVICE_THEMES = [
    ("タンカー・LNG船", r"tankers?\b|lng carriers?|crude oil|refined products|product tankers|liquefied|barges?"),
    ("オフショア支援船", r"offshore|subsea|supply vessels"),
    ("コンテナ・ばら積み船", r"containerships?|container vessels?|dry bulk|bulk carriers?|drybulk|capesize|panamax"),
    ("物流・宅配", r"logistics|freight|parcel|deliver|supply chain|less-than-truckload|\bltl\b|truckload|warehous"
                 r"|intermodal|forwarding"),
    ("鉄道", r"\brail"),
    ("航空会社", r"airlines?|air transportation|passengers?|flights?\b|frequent flyer"),
    ("航空機・部品", r"aerospace|aircraft|aviation|jet engines?"),
    ("建機・農機", r"construction (?:equipment|machinery)|mining equipment|agricultur|tractor|\bfarm|excavator|forestry"),
    ("トラック・バス・特装車", r"\btrucks?\b|buses|school bus|forklift|cranes?\b|lift trucks|specialty vehicles|trailers?"
                             r"|street sweepers|refuse"),
    ("機器レンタル・リース", r"rental|leasing|leases?\b|lessor"),
    ("人材派遣・採用", r"staffing|recruit|talent|employment|workforce solutions|professional employer|\bpeo\b|payroll"),
    ("コンサル・政府向け", r"consulting|advisory|government (?:services|agencies|contract)|federal|intelligence community"
                        r"|research and advisory"),
    ("警備・防犯・安全", r"security|alarm|guard|surveillance|public safety|body cameras?|taser|monitoring services"
                      r"|fire protection|safety (?:products|equipment)|protective equipment"),
    ("施設管理・ユニフォーム", r"janitorial|facility (?:services|management|solutions)|cleaning|uniforms?|workplace supplies"
                             r"|food services?"),
    ("決済・カード", FINANCE_THEMES[3][1]),
    ("データ・分析", r"data analytics|analytics|data and analytics|risk assessment"),
    ("電子部品商社", r"electronic components|semiconductors|interconnect|passive components"),
    ("ライセンス・知財", r"licens|patents?|intellectual property"),
    ("廃棄物・リサイクル", r"\bwaste|recycl|landfill|environmental services|hazardous"),
    ("AI・データセンター", r"data cent|artificial intelligence|\bai\b|servers?\b|cloud"),
    ("工具・作業用品", r"\btools?\b|power tools|hand tools|outdoor power|fasteners"),
    ("自動車オークション・中古車", r"auction|salvage|remarketing|used vehicles?|wholesale vehicles?"),
]

# 保険
INSURANCE_THEMES = [
    ("再保険", r"reinsurance"),
    ("専門保険（E&S）", r"excess and surplus|\be&s\b|specialty (?:insurance|commercial|lines|property)|professional liability"
                      r"|directors and officers|cyber (?:insurance|liability)|niche"),
    ("住宅・災害保険", r"homeowners|catastrophe|flood|hurricane|florida|wind|earthquake"),
    ("自動車保険", r"personal auto|auto(?:mobile)? insurance|private passenger|non-standard auto|motorcycle"),
    ("労災・企業保険", r"workers' compensation|workers compensation|commercial (?:auto|property|liability|lines)|general liability"),
    ("生命保険・年金", r"life insurance|annuit|retirement|pension"),
    ("医療・歯科保険", r"medical (?:stop-loss|insurance)|dental|supplemental health|accident and health|health insurance"),
    ("保証・権原保険", r"mortgage insurance|title insurance|surety|warrant|credit insurance"),
    ("保険代理店・仲介", r"brokers?\b|brokerage|agenc(?:y|ies)|risk management|consulting|insurance distribution|wholesale"),
]

# 不動産・REIT
REALESTATE_THEMES = [
    ("データセンター", r"data cent"),
    ("通信塔", r"\btowers?\b|wireless infrastructure|cell sites?|communications sites"),
    ("物流倉庫", r"industrial|logistics|warehouse|distribution (?:facilities|centers)"),
    ("医療・高齢者施設", r"seniors? housing|seniors\b|older adults|aging|healthcare|health care|medical office|skilled nursing|hospitals?\b|life science"),
    ("賃貸住宅", r"apartments?|multifamily|single-family|manufactured (?:housing|homes?)|residential|rental homes|rv resorts"),
    ("商業施設・ネットリース", r"shopping|retail|net[- ]lease|outlets?|grocery-anchored|malls?\b|single-unit commercial|freestanding"),
    ("ホテル", r"hotels?\b|lodging|resorts?\b|hospitality"),
    ("オフィス", r"office|workplaces?"),
    ("広告看板", r"billboards?|outdoor advertising|advertising (?:displays|structures)"),
    ("トランクルーム", r"self-storage|storage"),
    ("カジノ・娯楽施設", r"gaming|casino|experiential|entertainment"),
    ("林業・農地", r"timber|farmland|forest"),
    ("住宅ローン・不動産融資", r"mortgage|residential (?:loans|whole loans)|agency (?:rmbs|securities)|commercial real estate loans"),
    ("不動産仲介・サービス", r"brokerage|agents?\b|property management|title|real estate services|listings"),
]

# 優先するテーマ（主力でなくても注目されやすい事業）: {テーマ: 事業説明に何回出てきたら優先するか}。
# 暗号資産・量子は「それも扱う」「共同開発している」程度の会社が多いので 2 回以上
PRIORITY = {"原子力・ウラン": 1, "暗号資産": 2, "量子コンピュータ": 2, "eVTOL・空飛ぶクルマ": 1}
# 優先テーマを使わない一覧（資源大手はウランを「ついでに」産出していることが多い。ウラン専業は業種 Uranium で判定）
NO_PRIORITY = {id(RESOURCE_THEMES)}

# 先に選ぶテーマ（LEAD）: その業種の会社なら、出てくる回数が少なくてもこちらを選ぶ。
#   医療保険の会社は医療サービス（Optum など）の説明が長い。小売は売り物（食品など）の説明が長い
HEALTH_PLAN_THEMES = list(HEALTH_SERVICE_THEMES)
RETAIL_THEMES = list(CONSUMER_THEMES)
RAIL_THEMES = list(SERVICE_THEMES)
LEAD = {
    id(HEALTH_PLAN_THEMES): {"医療保険・メディケア"},
    id(RETAIL_THEMES): {"ディスカウント・量販", "スーパー", "コンビニ・ガソリンスタンド", "家電・ゲーム販売"},
    id(RAIL_THEMES): {"鉄道"},
}

SOFTWARE_THEMES = [("暗号資産", FINANCE_THEMES[0][1]), HARDWARE_THEMES[-1]] + SOFTWARE_THEMES

# キーワードの出てくる回数で選ぶテーマ一覧（同じ回数なら先に出てくる方）。
# 半導体・電機・航空防衛・金融は、冒頭に複数の事業が並ぶ会社が多く「いちばん先」だと外れやすい
COUNT_MODE = {id(r) for r in (HARDWARE_THEMES, ENERGY_INFRA_THEMES, AERO_THEMES, FINANCE_THEMES,
                               HEALTH_SERVICE_THEMES, LEISURE_THEMES, CONSUMER_THEMES, RESOURCE_THEMES,
                               SERVICE_THEMES, INSURANCE_THEMES, REALESTATE_THEMES, HEALTH_PLAN_THEMES,
                               RETAIL_THEMES, RAIL_THEMES)}

INDUSTRY_THEMES = {
    **dict.fromkeys(["Software - Infrastructure", "Software - Application", "Information Technology Services",
                     "Internet Content & Information", "Electronic Gaming & Multimedia"], SOFTWARE_THEMES),
    **dict.fromkeys(["Biotechnology", "Drug Manufacturers - General",
                     "Drug Manufacturers - Specialty & Generic"], PHARMA_THEMES),
    **dict.fromkeys(["Medical Devices", "Medical Instruments & Supplies", "Diagnostics & Research"],
                    DEVICE_THEMES),
    **dict.fromkeys(["Semiconductors", "Semiconductor Equipment & Materials", "Electronic Components",
                     "Computer Hardware", "Communication Equipment", "Scientific & Technical Instruments",
                     "Consumer Electronics"], HARDWARE_THEMES),
    **dict.fromkeys(["Electrical Equipment & Parts", "Specialty Industrial Machinery", "Engineering & Construction",
                     "Building Products & Equipment", "Industrial Distribution", "Conglomerates",
                     "Utilities - Regulated Electric", "Utilities - Independent Power Producers",
                     "Utilities - Renewable", "Utilities - Diversified", "Solar", "Uranium",
                     "Metal Fabrication", "Pollution & Treatment Controls"], ENERGY_INFRA_THEMES),
    **dict.fromkeys(["Aerospace & Defense"], AERO_THEMES),
    **dict.fromkeys(["Capital Markets", "Financial Data & Stock Exchanges", "Asset Management", "Credit Services",
                     "Financial Conglomerates", "Mortgage Finance"], FINANCE_THEMES),
    **dict.fromkeys(["Medical Care Facilities", "Health Information Services",
                     "Medical Distribution", "Pharmaceutical Retailers"], HEALTH_SERVICE_THEMES),
    "Healthcare Plans": HEALTH_PLAN_THEMES,
    "Railroads": RAIL_THEMES,
    **dict.fromkeys(["Entertainment", "Leisure", "Resorts & Casinos", "Gambling", "Lodging", "Travel Services",
                     "Broadcasting", "Publishing", "Advertising Agencies", "Telecom Services", "Personal Services",
                     "Education & Training Services", "Recreational Vehicles"], LEISURE_THEMES),
    **dict.fromkeys(["Restaurants", "Apparel Manufacturing", "Footwear & Accessories",
                     "Luxury Goods", "Internet Retail", "Household & Personal Products", "Beverages - Non-Alcoholic",
                     "Beverages - Brewers", "Beverages - Wineries & Distilleries", "Packaged Foods", "Confectioners",
                     "Tobacco", "Farm Products", "Food Distribution", "Furnishings, Fixtures & Appliances",
                     "Residential Construction", "Auto Parts", "Auto Manufacturers",
                     "Auto & Truck Dealerships", "Textile Manufacturing", "Packaging & Containers"], CONSUMER_THEMES),
    **dict.fromkeys(["Discount Stores", "Grocery Stores", "Department Stores", "Specialty Retail", "Apparel Retail",
                     "Home Improvement Retail"], RETAIL_THEMES),
    **dict.fromkeys(["Oil & Gas Midstream", "Oil & Gas E&P", "Oil & Gas Equipment & Services",
                     "Oil & Gas Refining & Marketing", "Oil & Gas Integrated", "Oil & Gas Drilling",
                     "Thermal Coal", "Coking Coal", "Utilities - Regulated Gas", "Specialty Chemicals", "Chemicals",
                     "Building Materials", "Steel", "Gold", "Silver", "Copper", "Aluminum",
                     "Other Industrial Metals & Mining", "Other Precious Metals & Mining", "Agricultural Inputs",
                     "Lumber & Wood Production", "Paper & Paper Products"], RESOURCE_THEMES),
    **dict.fromkeys(["Marine Shipping", "Integrated Freight & Logistics", "Trucking", "Airlines",
                     "Airports & Air Services", "Rental & Leasing Services", "Farm & Heavy Construction Machinery",
                     "Specialty Business Services", "Staffing & Employment Services", "Consulting Services",
                     "Security & Protection Services", "Waste Management", "Tools & Accessories",
                     "Business Equipment & Supplies", "Electronics & Computer Distribution"], SERVICE_THEMES),
    **dict.fromkeys(["Utilities - Regulated Water"], ENERGY_INFRA_THEMES),
    **dict.fromkeys(["Insurance - Property & Casualty", "Insurance - Life", "Insurance Brokers",
                     "Insurance - Specialty", "Insurance - Diversified", "Insurance - Reinsurance"], INSURANCE_THEMES),
    **dict.fromkeys(["REIT - Retail", "REIT - Industrial", "REIT - Healthcare Facilities", "REIT - Residential",
                     "REIT - Specialty", "REIT - Diversified", "REIT - Mortgage", "REIT - Office",
                     "REIT - Hotel & Motel", "Real Estate Services", "Real Estate - Development",
                     "Real Estate - Diversified"], REALESTATE_THEMES),
}

_ALL_RULES = (SOFTWARE_THEMES, PHARMA_THEMES, DEVICE_THEMES, HARDWARE_THEMES, ENERGY_INFRA_THEMES,
              AERO_THEMES, FINANCE_THEMES, HEALTH_SERVICE_THEMES, LEISURE_THEMES, CONSUMER_THEMES,
              RESOURCE_THEMES, SERVICE_THEMES, INSURANCE_THEMES, REALESTATE_THEMES, HEALTH_PLAN_THEMES,
              RETAIL_THEMES, RAIL_THEMES)
_COMPILED = {id(rules): [(name, re.compile(rx)) for name, rx in rules] for rules in _ALL_RULES}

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
    count_mode = id(rules) in COUNT_MODE
    lead = LEAD.get(id(rules), ())
    best = None
    for name, rx in _COMPILED[id(rules)]:
        hits = [m.start() for m in rx.finditer(text)]
        if not hits:
            continue
        # 優先テーマ（PRIORITY）は決めた回数以上出てくれば、位置や回数に関係なく先に選ぶ
        prio = name in PRIORITY and len(hits) >= PRIORITY[name] and id(rules) not in NO_PRIORITY
        key = (not prio, name not in lead, -len(hits) if count_mode else 0, hits[0])
        if best is None or key < best[0]:
            best = (key, name)
    return best[1] if best else ""
