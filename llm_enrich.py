import os
import json
import time
import requests
from tenacity import retry, stop_after_attempt, wait_exponential
from dotenv import load_dotenv
from pyairtable import Table, Api
load_dotenv()

AIRTABLE_API_KEY = os.environ['AIRTABLE_API_KEY']
BASE_ID = os.environ['AIRTABLE_BASE_ID']
APPLICANTS_TABLE = "Applicants"
GEMINI_API_KEY = os.environ['GEMINI_API_KEY']
GEMINI_MODEL = os.environ.get('GEMINI_MODEL', 'gemini-2.0-flash')

api = Api(AIRTABLE_API_KEY)
base = api.base(BASE_ID)
app_table = base.table(APPLICANTS_TABLE)

# Correct Gemini API endpoint
GEMINI_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"

HEADERS = {
    "Content-Type": "application/json"
}

PROMPT_TEMPLATE = """
You are a recruiting analyst. Given this JSON applicant profile, do four things:
1. Provide a concise <=75-word summary.
2. Rate quality 1-10 (integer).
3. List any data gaps or inconsistencies.
4. Suggest up to three follow-up questions.

Return exactly in plain text:
Summary: <text>
Score: <integer>
Issues: <comma-separated list or 'None'>
Follow-Ups:
- question 1
- question 2
"""

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=10))
def call_gemini(payload):
    r = requests.post(GEMINI_ENDPOINT, headers=HEADERS, json=payload, timeout=30)
    if r.status_code != 200:
        print(f"  Gemini API error {r.status_code}: {r.text}")
        raise Exception(f"Gemini API error {r.status_code}: {r.text}")
    return r.json()

def build_prompt_from_json(app_json):
    return PROMPT_TEMPLATE + "\n\nApplicant JSON:\n" + json.dumps(app_json, indent=2)

def parse_response_text(text):
    res = {"summary": None, "score": None, "issues": None, "follow_ups": None}
    lines = text.splitlines()
    buf_followups = []
    for line in lines:
        line = line.strip()
        if line.startswith("Summary:"):
            res['summary'] = line[len("Summary:"):].strip()
        elif line.startswith("Score:"):
            try:
                res['score'] = int(line[len("Score:"):].strip())
            except:
                res['score'] = None
        elif line.startswith("Issues:"):
            res['issues'] = line[len("Issues:"):].strip()
        elif line.startswith("- "):
            buf_followups.append(line[2:].strip())
    if buf_followups:
        res['follow_ups'] = "\n".join([f"- {q}" for q in buf_followups])
    return res

def enrich_applicant(app_record):
    comp = app_record['fields'].get('Compressed JSON')
    if not comp:
        print(f"  Skipping {app_record['id']}: no Compressed JSON")
        return
    
    try:
        app_json = json.loads(comp)
    except json.JSONDecodeError as e:
        print(f"  Invalid JSON: {e}")
        return
    
    prompt = build_prompt_from_json(app_json)
    
    # Correct Gemini API payload format
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": prompt
                    }
                ]
            }
        ],
        "generationConfig": {
            "maxOutputTokens": 512,
            "temperature": 0.3
        }
    }
    
    print(f"  Calling Gemini for {app_record['fields'].get('Applicant ID', app_record['id'])}...")
    resp = call_gemini(payload)
    
    # Parse Gemini response format
    try:
        out_text = resp['candidates'][0]['content']['parts'][0]['text']
    except (KeyError, IndexError) as e:
        print(f"  Failed to parse response: {e}")
        print(f"  Response: {resp}")
        return
    
    parsed = parse_response_text(out_text)
    
    # Write back to Airtable
    fields = {}
    if parsed['summary'] is not None:
        fields['LLM Summary'] = parsed['summary']
    if parsed['score'] is not None:
        fields['LLM Score'] = parsed['score']
    if parsed['follow_ups'] is not None:
        fields['LLM Follow-Ups'] = parsed['follow_ups']
    
    if fields:
        try:
            app_table.update(app_record['id'], fields)
            print(f"  ✓ Enriched {app_record['fields'].get('Applicant ID', app_record['id'])}")
        except Exception as e:
            print(f"  ✗ Airtable update error: {e}")
            print(f"    Tried to write fields: {list(fields.keys())}")
            raise
    
    time.sleep(0.5)  # Rate limit

def enrich_all_pending():
    print("Fetching applicants to enrich...")
    apps = app_table.all(formula="AND(NOT({Compressed JSON} = ''), OR({LLM Score} = '', {LLM Score} = BLANK()))")
    print(f"Found {len(apps)} applicants\n")
    
    for a in apps:
        try:
            enrich_applicant(a)
        except Exception as e:
            app_id = a['fields'].get('Applicant ID', a['id'])
            print(f"  ✗ LLM enrich failed for {app_id}: {type(e).__name__}: {str(e)[:80]}")

if __name__ == "__main__":
    enrich_all_pending()