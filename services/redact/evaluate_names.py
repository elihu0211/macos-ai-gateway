"""Measure the names Apple's on-device model finds in text (redaction.names), on invented sentences.

    scripts/setup.sh    # builds the helper
    uv run --locked --project services/redact python services/redact/evaluate_names.py

Every name here stands without a label the rules know, among texts that hold none: street names, companies, form
headings. It reads no picture; services/redact/evaluate.py measures the whole service on drawn pages. Run it again
after an update of macOS, which may bring another model. The wording of the question was chosen on another set, so
do not tune it against this one. All of it is made up; the numbers are not the accuracy on real paperwork.
"""
from __future__ import annotations

import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "redact" / "src")]

import redaction  # noqa: E402
from redaction.names import HELPER  # noqa: E402

SURNAMES = list("陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周徐蘇葉莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜傅侯曹薛丁卓阮馬董温唐藍石蔣古紀姚連馮歐程湯田康姜白汪鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳凃邵")
COMPOUND = ["歐陽","張簡","范姜","司徒"]
GIVEN = "怡君雅婷志明俊傑淑芬美玲家豪建宏佳蓉欣妤宗翰冠宇詩涵柏翰承恩淑惠文彥秀英金水春嬌添財惠美麗華國華信宏雅雯彥廷品妍宥蓁子軒思妤昱廷郁婷佩珊振宇明哲玉蘭阿珠"
ENGLISH = ["John Carter","Mei-ling Wu","David Chen","Sarah Johnson","Kevin Lin","Emily Huang","Michael Brown","Yu-ting Hsu","Robert Tanaka","Anna Schmidt","Jason Wang","Grace Liu"]

def person(rng: random.Random) -> str:
    if rng.random() < 0.08:
        return rng.choice(COMPOUND) + "".join(rng.sample(GIVEN, 2))
    return rng.choice(SURNAMES) + "".join(rng.sample(GIVEN, rng.choice([1, 2, 2, 2, 2])))


# {n} a name, {e} a name in Latin letters, {a} a nickname
TEMPLATES = {
 "sentence": [
  "依據{n}於三月五日提出的申請，本局核准展延。","貨款已由{n}於昨日匯入，請查收。","{n}表示，當天下午並未看到任何異狀。","本次清運由司機{n}執行，隨車人員為{n}。",
  "茲證明{n}自民國一一〇年起任職於本公司。","如有疑問，請洽業務部{n}，分機二三一。","經查{n}名下並無其他不動產。","甲方代表{n}與乙方代表{n}於台中簽約。",
  "護理師發現{n}於夜間自行下床。","房東{n}要求{n}在月底前搬離。","感謝{n}、{n}及{n}的協助。","這筆訂單原本是{n}負責的，現在改由{n}接手。",
  "{n}的戶籍仍在南投。","下週由{n}代理{n}的職務。","警方通知{n}到案說明。","客戶{n}反映包裝破損，要求換貨。"],
 "label": ["負責人：{n}","承辦人：{n}","代表人　{n}","駕駛人：{n}","簽收人：{n}","經手人：{n}","立書人：{n}","被保險人 {n}","法定代理人：{n}","製表：{n}　覆核：{n}","受文者：{n}","副本：{n}、{n}、{n}","家長簽章：{n}","病患姓名\n{n}","報告人：{n} 博士","發票抬頭 {n}"],
 "honorific": ["{n}經理請您回電。","請轉告{n}醫師，門診改期。","{n}小姐的包裹已送達。","邀請{n}教授擔任審查委員。","{n}里長出席了說明會。","{n}老師今天請假。"],
 "nickname": ["{a}說她明天不來了。","記得幫{a}帶便當。","{a}昨天又跌倒了。","這件事只有{a}知道。"],
 "english": ["Invoice approved by {e}.","{e} will join the call at 3 pm.","Dear {e}, your parcel has shipped.","聯絡窗口為 {e}，請直接寄信。","Witnessed by {e} and {e}."],
 "page": [
  "清運紀錄表\n日期 2026年3月2日\n車號 ABC-1234\n駕駛 {n}\n地點 新北市板橋區文化路一段\n重量 1,250 公斤\n現場確認 {n}",
  "會議紀錄\n時間：三月十日上午十時\n地點：第二會議室\n主席：{n}\n出席：{n}、{n}、{n}\n紀錄：{n}\n決議：下次會議訂於四月召開。",
  "送貨單\n大安環保股份有限公司\n品名 數量 單價\n活性碳 20 350\n送貨員 {n}\n收貨 {n}\n合計 7,000",
  "敬啟者：\n本人{n}茲委託{n}代為辦理車輛過戶事宜，\n特立此書為憑。\n中華民國一一五年五月一日"],
 "negative": [
  "臺南市東區裕農路三百號五樓","忠孝復興站出口右轉","由中山北路往民權東路方向","台灣高鐵左營站","安平港第三號碼頭","信義鄉明德村產業道路",
  "華南商業銀行和平分行","大同股份有限公司","永豐餘造紙","長榮海運貨櫃","李記牛肉麵","成功大學環境工程學系",
  "本合約一式兩份，雙方各執一份。","請於高溫下避免陽光直射。","周邊道路白天禁止停車。","謝謝您的來信，我們將儘速回覆。","許多民眾反映路燈故障。","曾經申請者不得重複提出。","何時可以安排複查？","連續三日降雨造成積水。",
  "石灰、白土及活性氧化鋁","金屬廢料應分類貯存","春節期間暫停收運","清明連假高速公路壅塞","本署依廢棄物清理法第二十八條辦理。",
  "姓名　電話　地址","負責人簽章：","總經理室","客服中心服務專員","第三方公正單位","Terms and Conditions apply.","Ship to Warehouse B, Gate 4.","Apple Vision Framework","Taipei Main Station","Monday, March 2"],
}
NICKNAMES = ["阿美","小陳","阿明","老王","阿珠姨","小芬","阿德","大雄","阿嬤美花","小林"]

REPEATS = {"sentence": 3, "label": 2, "honorific": 2, "nickname": 2, "english": 2, "page": 3}
SEED = 20261226


def texts() -> list[tuple[str, str, list[str]]]:
    """(kind, text, the names in it)"""
    rng = random.Random(SEED)
    makers = {"{n}": lambda: person(rng), "{e}": lambda: rng.choice(ENGLISH), "{a}": lambda: rng.choice(NICKNAMES)}
    out: list[tuple[str, str, list[str]]] = []
    for kind, templates in TEMPLATES.items():
        for _ in range(REPEATS.get(kind, 1)):
            for text in templates:
                names: list[str] = []
                for mark, make in makers.items():
                    while mark in text:
                        name = make()
                        while name in names:
                            name = make()
                        names.append(name)
                        text = text.replace(mark, name, 1)
                out.append((kind, text, names))
    return out


def main() -> None:
    if not HELPER.is_file():
        sys.exit("the helper is not built: run scripts/setup.sh")
    total: Counter[str] = Counter()
    missed: Counter[str] = Counter()
    wrong = empty = unanswered = 0
    for kind, text, names in texts():
        answer = redaction.find_names(text)
        unanswered += not answer.complete
        covered = {i for found in answer.found for start in range(len(text)) if text.startswith(found, start)
                   for i in range(start, start + len(found))}
        spans = [(text.index(name), text.index(name) + len(name)) for name in names]
        total[kind] += len(names)
        missed[kind] += sum(not set(range(start, end)) <= covered for start, end in spans)
        if not names:
            empty += 1
            wrong += bool(covered)
    for kind, count in total.items():
        if count:
            print(f"{kind:10} {count - missed[kind]:4} / {count}")
    print(f"{'all':10} {total.total() - missed.total():4} / {total.total()} names found")
    print(f"something painted in {wrong} of {empty} texts that hold no name; {unanswered} texts not answered")


if __name__ == "__main__":
    main()
