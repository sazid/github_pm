import os
import requests
import re
from datetime import datetime, timedelta
from collections import defaultdict

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
if not GITHUB_TOKEN:
    raise ValueError("❌ GITHUB_TOKEN environment variable is not set. Please set it before running the script.")

# Define Repository Details
REPO_OWNER = "isaracorp"
REPO_NAME = "guardian-api-prototype"

GRAPHQL_URL = "https://api.github.com/graphql"
HEADERS = {"Authorization": f"Bearer {GITHUB_TOKEN}"}

def fetch_all_projects():
    query = """
    query($owner: String!, $repoName: String!) {
      repository(owner: $owner, name: $repoName) {
        projectsV2(first: 20) { nodes { id title } }
      }
      organization(login: $owner) {
        projectsV2(first: 20) { nodes { id title } }
      }
    }
    """
    resp = requests.post(GRAPHQL_URL, json={"query": query, "variables": {"owner": REPO_OWNER, "repoName": REPO_NAME}}, headers=HEADERS)
    data = resp.json().get("data", {})
    
    projects = []
    for p in data.get("repository", {}).get("projectsV2", {}).get("nodes", []):
        projects.append({"id": p["id"], "title": p["title"]})
    for p in data.get("organization", {}).get("projectsV2", {}).get("nodes", []):
        projects.append({"id": p["id"], "title": p["title"]})
    return projects

def select_project():
    projects = fetch_all_projects()
    if not projects:
        print("No projects found")
        return None

    print("Available Projects:")
    for i, p in enumerate(projects, 1):
        print(f"{i}. {p['title']}")

    try:
        selection = int(input("\nSelect a project by number: ")) - 1
        project = projects[selection]
        print(f"Selected project: {project['title']}")
        return project["id"]
    except (ValueError, IndexError):
        print("Invalid selection")
        return None

def fetch_kanban_columns(project_id):
    query = f"""
    query {{
      node(id: "{project_id}") {{
        ... on ProjectV2 {{
          fields(first: 10) {{
            nodes {{
              ... on ProjectV2SingleSelectField {{
                name
                options {{
                  id
                  name
                }}
              }}
            }}
          }}
        }}
      }}
    }}
    """
    resp = requests.post(GRAPHQL_URL, json={"query": query}, headers=HEADERS)
    if resp.status_code == 200:
        data = resp.json()
        project_data = data.get("data", {}).get("node", {})
        for field in project_data.get("fields", {}).get("nodes", []):
            if field.get("name") == "Status":
                return [option["name"] for option in field.get("options", [])]
    return []

def get_project_items_with_estimates_and_status(project_id):
    # First get project items with status
    query = """
    query($projectId: ID!) {
      node(id: $projectId) {
        ... on ProjectV2 {
          items(first: 100) {
            nodes {
              content {
                ... on Issue {
                  number
                }
              }
              fieldValues(first: 20) {
                nodes {
                  ... on ProjectV2ItemFieldNumberValue {
                    number
                    field {
                      ... on ProjectV2FieldCommon {
                        name
                      }
                    }
                  }
                  ... on ProjectV2ItemFieldSingleSelectValue {
                    name
                    field {
                      ... on ProjectV2FieldCommon {
                        name
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    resp = requests.post(GRAPHQL_URL, json={"query": query, "variables": {"projectId": project_id}}, headers=HEADERS)
    data = resp.json()
    
    if "errors" in data:
        return [], {}, {}
    
    # Build maps for estimates and status
    estimate_map = {}
    time_spent_map = {}
    status_map = {}
    issue_numbers = []
    
    items = data.get("data", {}).get("node", {}).get("items", {}).get("nodes", [])
    
    for item in items:
        issue_content = item.get("content")
        if not issue_content or "number" not in issue_content:
            continue
            
        number = issue_content["number"]
        issue_numbers.append(number)
        
        for fv in item.get("fieldValues", {}).get("nodes", []):
            field_name = fv.get("field", {}).get("name", "")
            if field_name == "Status":
                status_map[number] = fv.get("name")
            elif field_name == "Estimate":
                estimate_map[number] = fv.get("number") or 0
            elif field_name in ["Time Spent", "Spent"]:
                time_spent_map[number] = fv.get("number") or 0
    
    # Get all issues in batch from repository
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/issues?state=all&per_page=100"
    resp = requests.get(url, headers=HEADERS)
    all_repo_issues = resp.json() if resp.status_code == 200 else []
    
    # Match project items with repo issues
    issues = []
    for repo_issue in all_repo_issues:
        if repo_issue['number'] in issue_numbers:
            repo_issue["status"] = status_map.get(repo_issue['number'])
            issues.append(repo_issue)
    
    return issues, estimate_map, time_spent_map

def get_issue_sub_issues(issue_number):
    """Get sub-issues using GitHub's sub-issues API"""
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/issues/{issue_number}/sub_issues"
    resp = requests.get(url, headers=HEADERS)
    if resp.status_code == 200:
        return [sub['number'] for sub in resp.json()]
    return []

def find_parent_child_relationships(issues):
    parent_to_children = defaultdict(list)
    child_to_parent = {}
    
    # Method 1: Look for explicit parent references in issue bodies
    for issue in issues:
        body = issue.get('body', '') or ''
        title = issue.get('title', '') or ''
        text = (body + ' ' + title).lower()
        
        parent_patterns = [
            r'parent[:\s]*#(\d+)',
            r'relates?\s+to[:\s]*#(\d+)',
            r'part\s+of[:\s]*#(\d+)',
            r'child\s+of[:\s]*#(\d+)',
            r'sub\s+issue\s+of[:\s]*#(\d+)',
        ]
        
        for pattern in parent_patterns:
            parent_matches = re.findall(pattern, text)
            if parent_matches:
                parent_num = int(parent_matches[0])
                if any(i['number'] == parent_num for i in issues):
                    parent_to_children[parent_num].append(issue['number'])
                    child_to_parent[issue['number']] = parent_num
                    break
    
    # Method 2: Use GitHub's sub-issues API for issues with sub_issues_summary
    for issue in issues:
        if issue.get('sub_issues_summary', {}).get('total', 0) > 0:
            sub_issues = get_issue_sub_issues(issue['number'])
            for sub_num in sub_issues:
                if sub_num in [i['number'] for i in issues] and sub_num not in child_to_parent:
                    parent_to_children[issue['number']].append(sub_num)
                    child_to_parent[sub_num] = issue['number']
    
    return parent_to_children, child_to_parent

def get_milestones():
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/milestones"
    resp = requests.get(url, headers=HEADERS)
    return resp.json() if resp.status_code == 200 else []

def calculate_work_days(due_date_str):
    if not due_date_str:
        return 0
    
    due_date = datetime.strptime(due_date_str, "%Y-%m-%dT%H:%M:%SZ")
    today = datetime.now()
    
    if due_date <= today:
        return 0
    
    work_days = 0
    current = today
    while current.date() < due_date.date():
        if current.weekday() < 5:
            work_days += 1
        current += timedelta(days=1)
    
    return work_days

def get_risk_assessment(required_hours_per_day):
    if required_hours_per_day <= 5:
        return "LOW RISK - Comfortable timeline"
    elif required_hours_per_day <= 7:
        return "MEDIUM RISK - Manageable timeline"
    elif required_hours_per_day <= 9:
        return "HIGH RISK - Tight timeline"
    else:
        return "CRITICAL RISK - Insufficient time"

def analyze_column_milestone(all_issues, estimate_map, time_spent_map, column_name, milestone_title=None, milestone_data=None):
    # Filter issues by column
    column_issues = [i for i in all_issues if i.get('status') == column_name]
    
    # Filter by milestone if specified
    if milestone_title:
        column_issues = [i for i in column_issues if i.get('milestone') and i['milestone']['title'] == milestone_title]
    
    if not column_issues:
        if milestone_title:
            print(f"No issues found in milestone '{milestone_title}' under column '{column_name}'")
        else:
            print(f"No issues found in column '{column_name}'")
        return
    
    # Build parent-child relationships
    parent_to_children, child_to_parent = find_parent_child_relationships(column_issues)
    
    # Create issue lookup
    issue_lookup = {issue['number']: issue for issue in column_issues}
    
    # Categorize issues
    features = []
    tasks = []
    bugs = []
    all_assignees = set()
    
    for issue in column_issues:
        issue_type = issue.get('type', {}).get('name', 'Task')
        
        for assignee in issue.get('assignees', []):
            all_assignees.add(assignee['login'])
        
        if issue_type == 'Feature':
            features.append(issue)
        elif issue_type == 'Bug':
            bugs.append(issue)
        else:
            tasks.append(issue)
    
    # Calculate totals
    total_issues = len(column_issues)
    closed_issues = len([i for i in column_issues if i['state'] == 'closed'])
    open_issues = total_issues - closed_issues
    
    try:
        if milestone_title:
            num_developers = int(input(f"How many developers are working on milestone '{milestone_title}' in column '{column_name}'? "))
        else:
            num_developers = int(input(f"How many developers are working in column '{column_name}'? "))
    except ValueError:
        num_developers = len(all_assignees) if all_assignees else 1
    
    work_days_remaining = 0
    if milestone_data:
        work_days_remaining = calculate_work_days(milestone_data.get('due_on'))
    
    if milestone_title:
        print(f"\nColumn '{column_name}' - Milestone '{milestone_title}'")
        print("=" * 60)
    else:
        print(f"\nColumn '{column_name}' - All Issues")
        print("=" * 50)
    
    print(f"\n{total_issues} total issues • {closed_issues} closed • {open_issues} Open")
    print(f"Features: {len(features)}")
    print(f"Tasks: {len(tasks)}")
    print(f"Bugs: {len(bugs)}")
    print()
    print(f"Assigned Users ({len(all_assignees)}): {', '.join(sorted(all_assignees)) if all_assignees else 'None'}")
    if milestone_data:
        print(f"Developers: {num_developers} • Work days remaining: {work_days_remaining}")
    else:
        print(f"Developers: {num_developers}")
    
    total_estimated_hours = 0
    total_spent_hours = 0
    
    print()
    print("Feature Breakdown:")
    if len(features) < 1:
        print("\t[No Data Found]")
    
    # Process features (only root features - not children of other features)
    for feature in features:
        if feature['number'] not in child_to_parent:  # This is a root feature
            children = parent_to_children.get(feature['number'], [])
            
            if children:
                # Feature with sub-issues - sum from children
                feature_est = sum(estimate_map.get(child_num, 0) for child_num in children)
                feature_spent = sum(time_spent_map.get(child_num, 0) for child_num in children)
                
                print(f"#{feature['number']} {feature['title']} (est: {feature_est}hr spent: {feature_spent}hr)")
                
                for child_num in children:
                    if child_num in issue_lookup:
                        child_issue = issue_lookup[child_num]
                        est = estimate_map.get(child_num, 0)
                        spent = time_spent_map.get(child_num, 0)
                        print(f"\t> #{child_issue['number']} {child_issue['title']} (est: {est}hr spent: {spent}hr)")
                
                total_estimated_hours += feature_est
                total_spent_hours += feature_spent
            else:
                # Feature without sub-issues
                est = estimate_map.get(feature['number'], 0)
                spent = time_spent_map.get(feature['number'], 0)
                print(f"#{feature['number']} {feature['title']} (est: {est}hr spent: {spent}hr)")
                total_estimated_hours += est
                total_spent_hours += spent
    
    print()
    print("Tickets with no features:")
    if len(tasks) < 1 and len(bugs) < 1:
        print("\t[No Data Found]")
        
    # Process non-feature tickets that are not children of any issue
    tickets_no_estimation = []
    for issue in tasks + bugs:
        if issue['number'] not in child_to_parent:  # Not a child of any other issue
            est = estimate_map.get(issue['number'], 0)
            spent = time_spent_map.get(issue['number'], 0)
            if est > 0:
                print(f"#{issue['number']} {issue['title']} (est: {est}hr spent: {spent}hr)")
                total_estimated_hours += est
                total_spent_hours += spent
            else:
                tickets_no_estimation.append(issue)
    
    print()
    print("Tickets with no estimation:")
    if len(tickets_no_estimation) < 1:
        print("\t[No Data Found]")
    
    for issue in tickets_no_estimation:
        spent = time_spent_map.get(issue['number'], 0)
        print(f"#{issue['number']} {issue['title']} (est: 0hr spent: {spent}hr)")
    
    # Calculate capacity metrics
    remaining_hours = max(0, total_estimated_hours - total_spent_hours)
    
    if num_developers > 0 and work_days_remaining > 0:
        required_hours_per_dev_per_day = remaining_hours / (num_developers * work_days_remaining)
        capacity_utilization = (required_hours_per_dev_per_day / 7) * 100
        risk_assessment = get_risk_assessment(required_hours_per_dev_per_day)
        
        print(f"Required hours per developer per day: {required_hours_per_dev_per_day:.1f}hr")
        print(f"Capacity utilization: {capacity_utilization:.0f}% (assuming 7h/day)")
        print(f"Risk Assessment: {risk_assessment}")
    else:
        if milestone_data:
            print("Required hours per developer per day: N/A")
            print("Capacity utilization: N/A")
            print("Risk Assessment: Unable to calculate")
        else:
            single_dev_days = total_estimated_hours / 7 if total_estimated_hours > 0 else 0
            print(f"Single Developer Timeline: {single_dev_days:.1f} work days")

def main():
    # Select project
    project_id = select_project()
    if not project_id:
        return
    
    # Select kanban column
    print("\nFetching Kanban columns...")
    columns = fetch_kanban_columns(project_id)
    if not columns:
        print("No Kanban columns found")
        return
    
    print("Kanban Columns:")
    for i, col in enumerate(columns, 1):
        print(f"{i}. {col}")
    
    try:
        col_choice = int(input("\nSelect a Kanban column: ")) - 1
        selected_column = columns[col_choice]
        print(f"Selected column: {selected_column}")
    except (ValueError, IndexError):
        print("Invalid selection")
        return
    
    # Get all project data
    print(f"\nFetching all issues in project...")
    all_issues, estimate_map, time_spent_map = get_project_items_with_estimates_and_status(project_id)
    
    # Select milestone
    milestones = get_milestones()
    if not milestones:
        print("No milestones found")
        return
    
    print("\nAvailable Milestones:")
    for i, m in enumerate(milestones, 1):
        due_date = m.get('due_on', 'Not set')[:10] if m.get('due_on') else 'Not set'
        print(f"{i}. {m['title']} (Due: {due_date})")
    
    try:
        milestone_input = input("\nSelect milestone (or press Enter for all): ").strip()
        if milestone_input == "":
            # Show all issues in column
            analyze_column_milestone(all_issues, estimate_map, time_spent_map, selected_column)
        else:
            milestone_choice = int(milestone_input) - 1
            milestone = milestones[milestone_choice]
            analyze_column_milestone(all_issues, estimate_map, time_spent_map, selected_column, milestone["title"], milestone)
    except (ValueError, IndexError):
        print("Invalid selection")
        return

if __name__ == "__main__":
    main()
