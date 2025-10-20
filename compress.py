import os
import json
import time
from datetime import datetime
from pyairtable import Table, Api
from tenacity import retry, stop_after_attempt, wait_exponential
from dotenv import load_dotenv
load_dotenv()

AIRTABLE_API_KEY = os.environ['AIRTABLE_API_KEY']
BASE_ID = os.environ['AIRTABLE_BASE_ID']
api = Api(AIRTABLE_API_KEY)
base = api.base(BASE_ID)

# Table Names
APPLICANTS_TABLE = "Applicants"
PERSONAL_TABLE = "Personal Details"
EXPERIENCE_TABLE = "Work Experience"
SALARY_TABLE = "Salary Preferences"
SHORTLISTED_TABLE = "Shortlisted Leads"

# Tables
app_table = base.table(APPLICANTS_TABLE)
personal_table = base.table(PERSONAL_TABLE)
exp_table = base.table(EXPERIENCE_TABLE)
salary_table = base.table(SALARY_TABLE)
shortlist_table = base.table(SHORTLISTED_TABLE)

def fetch_children_by_applicant_record_id(applicant_record_id):
    personal = personal_table.all()
    experience = exp_table.all()
    salary = salary_table.all()
    personal = [r for r in personal if r['fields'].get('Applicant ID') and applicant_record_id in r['fields']['Applicant ID']]
    experience = [r for r in experience if r['fields'].get('Applicant ID') and applicant_record_id in r['fields']['Applicant ID']]
    salary = [r for r in salary if r['fields'].get('Applicant ID') and applicant_record_id in r['fields']['Applicant ID']]
    return personal, experience, salary

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=10))
def update_applicant_compressed_json(applicant_rec_id, compressed_json_str):
    try:
        app_table.update(applicant_rec_id, {"Compressed JSON": compressed_json_str})
        print(f"  ✓ Compressed JSON updated")
    except Exception as e:
        print(f"  ✗ Failed to update Compressed JSON: {e}")
        if hasattr(e, 'response'):
            print(f"  Response: {e.response.text if hasattr(e.response, 'text') else e.response}")
        raise

def update_applicant_status(applicant_rec_id, status):
    """Update the Shortlist Status field in Applicants table"""
    try:
        app_table.update(applicant_rec_id, {"Shortlist Status": status})
        print(f"  ✓ Status updated to: {status}")
    except Exception as e:
        error_msg = str(e)
        if "INVALID_MULTIPLE_CHOICE_OPTIONS" in error_msg:
            print(f"  ⚠ Skipping status update - '{status}' option not found in Shortlist Status field")
            print(f"  → Add '{status}' as an option in Airtable's Shortlist Status field")
        else:
            print(f"  ✗ Failed to update status: {e}")
            raise

def build_json(personal_rows, experience_rows, salary_rows):
    personal = personal_rows[0]['fields'] if personal_rows else {}
    salary = salary_rows[0]['fields'] if salary_rows else {}
    exp_list = []
    for r in experience_rows:
        f = r.get('fields', {})
        exp_list.append({
            "company": f.get('Company'),
            "title": f.get('Title'),
            "start": f.get('Start'),
            "end": f.get('End'),
            "technologies": f.get('Technologies')
        })
    obj = {
        "personal": {
            "name": personal.get('Full Name'),
            "email": personal.get('Email'),
            "location": personal.get('Location'),
            "linkedin": personal.get('LinkedIn')
        },
        "experience": exp_list,
        "salary": {
            "preferred_rate": salary.get('Preferred Rate'),
            "minimum_rate": salary.get('Minimum Rate'),
            "currency": salary.get('Currency'),
            "availability_hrs_per_week": salary.get('Availability (hrs/wk)')
        }
    }
    return obj

def years_between(start, end):
    # Calculate rounded years between two 'YYYY-MM-DD' dates
    try:
        s = datetime.strptime(start, "%Y-%m-%d")
        e = datetime.strptime(end, "%Y-%m-%d")
        return max(0, (e - s).days / 365.25)
    except Exception:
        return 0

def meets_shortlist_criteria(obj):
    # Experience: 4+ years OR Tier-1 company
    exp_years = 0
    tier1_companies = {"Google", "Meta", "OpenAI", "Microsoft", "Amazon"}
    has_tier1 = False
    for job in obj.get("experience", []):
        start = job.get("start")
        end = job.get("end")
        company = (job.get("company") or "").strip()
        if company in tier1_companies:
            has_tier1 = True
        exp_years += years_between(start, end) if start and end else 0
    sal = obj.get("salary", {})
    try:
        rate = float(sal.get("preferred_rate") or 0)
        avail = float(sal.get("availability_hrs_per_week") or 0)
    except Exception:
        rate = 0
        avail = 0
    loc = (obj.get("personal", {}).get("location") or "").strip().lower()
    allowed_locs = {"us", "canada", "uk", "germany", "india"}
    loc_okay = any(l in loc for l in allowed_locs)
    
    exp_check = exp_years >= 4 or has_tier1
    rate_check = 0 < rate <= 100
    avail_check = avail >= 20
    loc_check = loc_okay
    
    checklist = [exp_check, rate_check, avail_check, loc_check]
    
    return all(checklist), {
        "exp_years": round(exp_years, 2),
        "has_tier1": has_tier1,
        "rate": rate,
        "avail": avail,
        "loc": loc,
        "exp_check": exp_check,
        "rate_check": rate_check,
        "avail_check": avail_check,
        "loc_check": loc_check,
        "passed_checks": sum(checklist),
        "total_checks": len(checklist)
    }

def already_shortlisted(applicant_record):
    """Prevent double-shortlisting by checking Applicant ID field"""
    results = shortlist_table.all()
    applicant_id = applicant_record['fields'].get('Applicant ID')
    return any(r["fields"].get("Applicant ID") and applicant_id in r["fields"]["Applicant ID"] for r in results)

def create_shortlisted_lead(applicant_record, obj, analysis):
    """Create a new record in Shortlisted Leads table"""
    reason = f"{analysis['exp_years']} yrs exp, Tier-1: {analysis['has_tier1']}, Rate: ${analysis['rate']}, Hrs: {analysis['avail']}/wk, Location: {analysis['loc']}"
    
    # Single attempt with the correct field name
    # Note: "Created At" is removed because it's a computed field in Airtable
    fields = {
        "Applicant ID": [applicant_record['id']],
        "Compressed JSON": json.dumps(obj, ensure_ascii=False),
        "Score Reason": reason
    }
    
    try:
        result = shortlist_table.create(fields)
        print(f"✓ Created Shortlisted Lead for {applicant_record['fields'].get('Applicant ID')}")
        print(f"  Record ID: {result['id']}")
        return True
    except Exception as e:
        error_msg = str(e)
        print(f"✗ Failed to create shortlisted lead")
        print(f"  Error: {error_msg}")
        
        # Enhanced debugging
        if "UNKNOWN_FIELD_NAME" in error_msg or "Unknown field name" in error_msg:
            print(f"\n  📋 DEBUGGING INFO:")
            print(f"  → The Shortlisted Leads table is missing one or more fields")
            print(f"  → Expected fields:")
            print(f"     • 'Applicant ID' (Link to Applicants table)")
            print(f"     • 'Compressed JSON' (Long text)")
            print(f"     • 'Score Reason' (Long text)")
            print(f"     • 'Created At' (Single line text or Date)")
            print(f"\n  → Check the exact spelling and field types in Airtable")
            
        if hasattr(e, 'response') and hasattr(e.response, 'text'):
            print(f"  Full API response: {e.response.text}")
        
        return False

def compress_for_applicant(applicant_record):
    applicant_record_id = applicant_record['id']
    applicant_id = applicant_record['fields'].get('Applicant ID', 'Unknown')
    
    print(f"Processing {applicant_id}...")
    
    personal, experience, salary = fetch_children_by_applicant_record_id(applicant_record_id)
    obj = build_json(personal, experience, salary)
    compressed = json.dumps(obj, ensure_ascii=False)
    
    # Update Compressed JSON
    update_applicant_compressed_json(applicant_record['id'], compressed)
    
    # Check shortlist criteria
    qualifies, analysis = meets_shortlist_criteria(obj)
    
    print(f"  Analysis: {analysis['passed_checks']}/{analysis['total_checks']} checks passed")
    print(f"  - Experience: {analysis['exp_years']} yrs, Tier-1: {analysis['has_tier1']} [{'✓' if analysis['exp_check'] else '✗'}]")
    print(f"  - Rate: ${analysis['rate']} (must be ≤$100) [{'✓' if analysis['rate_check'] else '✗'}]")
    print(f"  - Hours: {analysis['avail']}/wk (must be ≥20) [{'✓' if analysis['avail_check'] else '✗'}]")
    print(f"  - Location: {analysis['loc']} [{'✓' if analysis['loc_check'] else '✗'}]")
    
    # Update status and create shortlisted lead if qualified
    if qualifies:
        if not already_shortlisted(applicant_record):
            success = create_shortlisted_lead(applicant_record, obj, analysis)
            if success:
                update_applicant_status(applicant_record['id'], "Shortlisted")
                print(f"✓ {applicant_id} marked as Shortlisted\n")
            else:
                update_applicant_status(applicant_record['id'], "Error")
                print(f"✗ {applicant_id} marked as Error\n")
        else:
            print(f"⊙ {applicant_id} already shortlisted, skipping\n")
    else:
        update_applicant_status(applicant_record['id'], "Not Qualified")
        print(f"○ {applicant_id} does not meet criteria\n")
    
    return compressed

def compress_all_pending():
    print("=" * 60)
    print("Starting Applicant Processing...")
    print("=" * 60 + "\n")
    
    # Check if status options exist
    print("⚠ IMPORTANT: Make sure these options exist in 'Shortlist Status' field:")
    print("   - Shortlisted")
    print("   - Not Qualified") 
    print("   - Error")
    print("   (Script will continue but won't update status if options are missing)\n")
    
    apps = app_table.all()
    print(f"Found {len(apps)} applicants to process\n")
    
    stats = {"shortlisted": 0, "not_qualified": 0, "errors": 0}
    
    for a in apps:
        try:
            compress_for_applicant(a)
            # Check final status
            status = app_table.get(a['id'])['fields'].get('Shortlist Status', '')
            if status == "Shortlisted":
                stats["shortlisted"] += 1
            elif status == "Not Qualified":
                stats["not_qualified"] += 1
            elif status == "Error":
                stats["errors"] += 1
        except Exception as e:
            print(f"✗ Critical error for {a['fields'].get('Applicant ID')}: {e}\n")
            stats["errors"] += 1
        time.sleep(0.3)  # basic rate limit
    
    print("=" * 60)
    print("Processing Complete!")
    print(f"Shortlisted: {stats['shortlisted']}")
    print(f"Not Qualified: {stats['not_qualified']}")
    print(f"Errors: {stats['errors']}")
    print("=" * 60)

if __name__ == "__main__":
    compress_all_pending()