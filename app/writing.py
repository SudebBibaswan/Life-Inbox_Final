"""Help while writing a note: the next word, suggested from the person's own notes, and autocorrect
for clear typos only.

Everything is built from the current owner's saved text (nothing is sent anywhere), plus a short
built-in list of common English words and common misspellings:
  * words:  the person's words with how often they wrote them, in the form they usually write them
            ("Rohan", "groceries"), to finish a word they are typing,
  * next:   for a word, the words that most often came after it in their notes (seen at least twice),
  * common: everyday English words, to finish a word when their notes don't have it yet,
  * fixes:  common misspellings and their correct form ("teh" -> "the"),
  * keep:   words autocorrect never changes: everyday Hinglish ("kuch", "yaar"), words of today
            ("wifi", "googled"), and words the person put back after a correction.
Real English words come from app/static/words-en.txt (SCOWL), read by app/static/spelling.js.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

MAX_WORDS = 2000
MAX_NEXT = 1500
NEXT_PER_WORD = 3
NEXT_MIN_COUNT = 2

_WORD = re.compile(r"[A-Za-z][A-Za-z']*")
# A new sentence (or line) starts a fresh run, so "milk. Call" does not teach "milk -> call"
_BREAK = re.compile(r"[.!?;:\n]+")

COMMON = """about above after again against almost already also always among another answer anything appointment
around arrive ask attach available back bank because become before begin being believe below better between bill
birthday book bought bring brother budget business busy call came cannot car care change check children choose city
class clean close coffee come coming company complete confirm could country course daily date daughter dead deadline
decide definitely delivery dentist dinner doctor does done during each early email energy enough evening every
everything exam exercise family father feel few finally find finish first flight follow food friday friend from
future garden gift give going good great groceries group happy have health hello help home hospital hotel house
however idea important insurance interview invoice january february march april june july august september october
november december keep kitchen know last later learn leave letter library light little look lunch maybe medicine
meeting message might milk minute monday money month morning mother movie much need never next night nothing notice
number office often only order other outside package parents party password payment people perhaps phone picture
place plan please possible practice prepare present price probably problem project property question quickly receipt
recipe remember renew rent reply report restaurant return review right school second send should sister something
sometimes soon start still study sunday sure system table thank thanks that their there these thing think this
those through thursday ticket today together tomorrow tonight travel trip tuesday until update usually vacation
very visit wait want water website wednesday week weekend weight which while with without wonderful work would
write wrong year yesterday young""".split()

FIXES = {
    "teh": "the", "hte": "the", "thier": "their", "recieve": "receive", "recieved": "received", "beleive": "believe",
    "acheive": "achieve", "wierd": "weird", "freind": "friend", "freinds": "friends", "tommorow": "tomorrow",
    "tomorow": "tomorrow", "tommorrow": "tomorrow", "tmrw": "tomorrow", "yesterady": "yesterday", "wendesday": "wednesday",
    "wensday": "wednesday", "febuary": "february", "calender": "calendar", "seperate": "separate", "definately": "definitely",
    "definatly": "definitely", "occured": "occurred", "occurence": "occurrence", "untill": "until", "accomodate": "accommodate",
    "adress": "address", "begining": "beginning", "buisness": "business", "comming": "coming", "concious": "conscious",
    "embarass": "embarrass", "enviroment": "environment", "existance": "existence", "goverment": "government",
    "grammer": "grammar", "happend": "happened", "immediatly": "immediately", "independant": "independent",
    "knowlege": "knowledge", "libary": "library", "maintainance": "maintenance", "neccessary": "necessary",
    "necesary": "necessary", "noticable": "noticeable", "posession": "possession", "prefered": "preferred",
    "probaly": "probably", "realy": "really", "reccomend": "recommend", "recomend": "recommend", "refered": "referred",
    "remeber": "remember", "rember": "remember", "resturant": "restaurant", "rythm": "rhythm", "shedule": "schedule",
    "succesful": "successful", "suprise": "surprise", "truely": "truly", "wich": "which", "whcih": "which",
    "becuase": "because", "becasue": "because", "beacuse": "because", "alot": "a lot", "abotu": "about", "aobut": "about",
    "appointmnet": "appointment", "appoinment": "appointment", "meeing": "meeting", "meetign": "meeting",
    "groceires": "groceries", "grocerys": "groceries", "medecine": "medicine", "insurence": "insurance",
    "reciept": "receipt", "recipt": "receipt", "payemnt": "payment", "pasword": "password", "dont": "don't",
    "doesnt": "doesn't", "didnt": "didn't", "isnt": "isn't", "wasnt": "wasn't", "cant": "can't", "wont": "won't",
    "shouldnt": "shouldn't", "couldnt": "couldn't", "wouldnt": "wouldn't", "im": "I'm", "ive": "I've",
    "youre": "you're", "theyre": "they're", "thats": "that's", "whats": "what's", "i": "I",
    "jsut": "just", "waht": "what", "taht": "that", "adn": "and", "nad": "and", "fro": "for", "wiht": "with",
    "wtih": "with", "thnaks": "thanks", "thansk": "thanks", "pleae": "please", "plese": "please",
}


# Everyday Hinglish, and words of today, that sit one letter away from an English word ("kuch" / "much",
# "yaar" / "year", "wifi" / "wife"): autocorrect leaves them alone.
KEEP = """hai hain ho hoon hu tha thi thay kya kyu kyun kyon kaise kaisa kaisi kab kahan kaha kidhar idhar udhar yahan
wahan waha yaha mein mai mera meri mere tera teri tere tum tumhara tumhari aap aapka aapki aapke hum hamara hamari
unka unki uska uski iska iski inka woh voh vo yeh nahi nhi nahin haan han ji accha acha achha achchha theek thik
sahi galat bahut bohot bhot bhoot thoda thodi thode zyada jyada kaam karo karna karne karke kar kiya kiye kari
karunga karungi karenge raha rahi rahe rehta rehti gaya gayi gaye jaana jana jao jaa aana aao aaj kal parso abhi
phir fir sab sabko kuch kuchh koi kisi kaun kon bhai bhaiya didi yaar yar dost ghar paisa paise khana pani chai
doodh sabzi dukaan bazaar mummy mumma mama nana nani dada dadi chacha chachi beta beti bas matlab lekin aur toh tho
bhi sirf wala wali wale waala dekho dekh dekhna bolo bol bata batao batana samjh samajh samjho pata chalo chal
lagta laga lagi hoga hogi honge hua hui hue mil milna milega milo dena dedo lena lelo rakh rakho sun suno padh
padhai likh likho puch pucho poocho jaldi der baad pehle saath sath liye wapas upar uper neeche niche andar bahar
aage peeche haa nai mat maat chahiye chaiye sakta sakti sakte skta tujhe mujhe humko unko isko usko inko bilkul
ekdum shayad zaroor jarur pakka sach jhooth kitna kitne kitni itna utna jitna kabhi hamesha roz rozana subah shaam
raat din hafta mahina saal ghanta kaafi kafi bohat thik hoga achi acchi bura buri naya nayi purana purani
ok okay wifi google googled whatsapp insta instagram youtube netflix swiggy zomato uber ola paytm gpay phonepe upi
otp pdf pdfs app apps emoji selfie vlog blog podcast covid zoom gmail iphone android laptop online offline login
logout signup username smartphone website screenshot lol omg btw fyi asap tbh idk gonna wanna gotta kinda sorta
yeah yep nope hmm haha hehe""".split()


def build_word_model(texts: list[str]) -> dict:
    counts: Counter[str] = Counter()
    surface: dict[str, Counter[str]] = defaultdict(Counter)
    pairs: dict[str, Counter[str]] = defaultdict(Counter)
    for text in texts:
        for run in _BREAK.split(text or ""):
            words = _WORD.findall(run)
            for i, w in enumerate(words):
                low = w.lower()
                if len(low) < 2:
                    continue
                counts[low] += 1
                # a capital only at the start of a run says nothing about how the word is written
                if i or not w[0].isupper() or w.isupper():
                    surface[low][w] += 1
                if i + 1 < len(words) and len(words[i + 1]) >= 2:
                    pairs[low][words[i + 1].lower()] += 1

    def form(low: str) -> str:
        seen = surface.get(low)
        return seen.most_common(1)[0][0] if seen else low

    words = [[form(w), n] for w, n in counts.most_common(MAX_WORDS)]
    ranked = sorted(((w, c) for w, c in pairs.items()), key=lambda p: -sum(p[1].values()))
    nxt = {}
    for w, after in ranked:
        best = [[form(n), c] for n, c in after.most_common(NEXT_PER_WORD) if c >= NEXT_MIN_COUNT]
        if best:
            nxt[w] = best
        if len(nxt) == MAX_NEXT:
            break
    return {"words": words, "next": nxt, "common": COMMON, "fixes": FIXES, "keep": KEEP}
