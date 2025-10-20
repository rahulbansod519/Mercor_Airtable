import os
import json
import time
import logging
from pyairtable import Table, Api

from tenacity import retry, stop_after_attempt, wait_exponential
from dotenv import load_dotenv
load_dotenv()

# Enable debug logging
logging.basicConfig(level=logging.ERROR)

AIRTABLE_API_KEY = os.environ['AIRTABLE_API_KEY']
BASE_ID = os.environ['AIRTABLE_BASE_ID']
api = Api(AIRTABLE_API_KEY)
base = api.base(BASE_ID)

APPLICANTS_TABLE = "Applicants"
PERSONAL_TABLE = "Personal Details"
EXPERIENCE_TABLE = "Work Experience"
SALARY_TABLE = "Salary Preferences"

app_table = base.table(APPLICANTS_TABLE)
personal_table = base.table(PERSONAL_TABLE)
exp_table = base.table(EXPERIENCE_TABLE)
salary_table = base.table(SALARY_TABLE)

def parse_json_string(s):
    return json.loads(s)

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=10))
def upsert_personal(applicant_id, personal_data, applicant_record_id):
    time.sleep(0.2)
    existing = personal_table.all(formula=f"{{Applicant ID}} = '{applicant_id}'")
    fields = {
        "Applicant ID": [applicant_record_id],
        "Full Name": personal_data.get("name"),
        "Email": personal_data.get("email"),
        "Location": personal_data.get("location"),
        "LinkedIn": personal_data.get("linkedin")
    }
    try:
        if existing:
            personal_table.update(existing[0]['id'], fields)
            print(f"    ✓ Updated personal record")
        else:
            personal_table.create(fields)
            print(f"    ✓ Created personal record")
    except Exception as e:
        print(f"    ✗ Personal error: {e}")
        raise

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=10))
def sync_experience(applicant_id, applicant_record_id, exp_list):
    time.sleep(0.2)
    existing = exp_table.all(formula=f"{{Applicant ID}} = '{applicant_id}'")
    
    if existing:
        record_ids_to_delete = [r['id'] for r in existing]
        exp_table.batch_delete(record_ids_to_delete)
        print(f"    ✓ Deleted {len(record_ids_to_delete)} experience records")

    if exp_list:
        records_to_create = []
        for item in exp_list:
            fields = {
                "Applicant ID": [applicant_record_id],
                "Company": item.get("company"),
                "Title": item.get("title"),
                "Start": item.get("start"),
                "End": item.get("end"),
                "Technologies": item.get("technologies")
            }
            records_to_create.append(fields)
        
        exp_table.batch_create(records_to_create)
        print(f"    ✓ Created {len(records_to_create)} experience records")

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=10))
def upsert_salary(applicant_id, applicant_record_id, salary_data):
    time.sleep(0.2)
    existing = salary_table.all(formula=f"{{Applicant ID}} = '{applicant_id}'")
    fields = {
        "Applicant ID": [applicant_record_id],
        "Preferred Rate": salary_data.get("preferred_rate"),
        "Minimum Rate": salary_data.get("minimum_rate"),
        "Currency": salary_data.get("currency"),
        "Availability (hrs/wk)": salary_data.get("availability_hrs_per_week"),
    }
    try:
        if existing:
            salary_table.update(existing[0]['id'], fields)
            print(f"    ✓ Updated salary record")
        else:
            salary_table.create(fields)
            print(f"    ✓ Created salary record")
    except Exception as e:
        print(f"    ✗ Salary error: {e}")
        raise

def decompress_one(applicant_record):
    comp = applicant_record['fields'].get('Compressed JSON')
    if not comp:
        return
    
    try:
        obj = parse_json_string(comp)
    except json.JSONDecodeError as e:
        print(f"  ✗ JSON parse error: {e}")
        raise
    
    applicant_id = applicant_record['fields'].get('Applicant ID')
    print(f"Processing {applicant_id}")
    
    try:
        upsert_personal(applicant_id, obj.get('personal', {}), applicant_record['id'])
    except Exception as e:
        print(f"  ✗ Personal upsert failed: {e}")
        raise
    
    try:
        sync_experience(applicant_id, applicant_record['id'], obj.get('experience', []))
    except Exception as e:
        print(f"  ✗ Experience sync failed: {e}")
        raise
    
    try:
        upsert_salary(applicant_id, applicant_record['id'], obj.get('salary', {}))
    except Exception as e:
        print(f"  ✗ Salary upsert failed: {e}")
        raise
    
    print(f"  ✓ Done")

def decompress_all():
    print("Fetching records...")
    apps = app_table.all(formula="NOT({Compressed JSON} = '')")
    print(f"Found {len(apps)} records to decompress\n")
    
    for i, a in enumerate(apps, 1):
        try:
            decompress_one(a)
        except Exception as e:
            print(f"  ✗ Failed: {type(e).__name__}: {str(e)[:100]}")
        
        print()

if __name__ == "__main__":
    decompress_all()