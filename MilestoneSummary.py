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

def get_project_items_with_estimates(project_id):
    query = """
    query($projectId: ID!) {
      node(id: $projectId) {
        ... on ProjectV2 {
          items(first: 50) {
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
        return {}, {}
    
    estimate_map = {}
    time_spent_map = {}
    
    for item in data["data"]["node"]["items"]["nodes"]:
        issue = item.get("content")
        if issue and "number" in issue:
            number = issue["number"]
            for fv in item.get("fieldValues", {}).get("nodes", []):
                field_name = fv.get("field", {}).get("name", "")
                if field_name == "Estimate":
                    estimate_map[number] = fv.get("number") or 0
                elif field_name in ["Time Spent", "Spent"]:
                    time_spent_map[number] = fv.get("number") or 0
    
    return estimate_map, time_spent_map

def get_milestones():
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/milestones"
    resp = requests.get(url, headers=HEADERS)
    return resp.json() if resp.status_code == 200 else []

def get_milestone_issues(milestone_id):
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/issues?milestone={milestone_id}&state=all&per_page=100"
    resp = requests.get(url, headers=HEADERS)
    return resp.json() if resp.status_code == 200 else []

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
    if required_hours_per_day <= 6:
        return "LOW RISK - Comfortable timeline"
    elif required_hours_per_day <= 7:
        return "MEDIUM RISK - Manageable timeline"
    elif required_hours_per_day <= 8:
        return "HIGH RISK - Tight timeline"
    else:
        return "CRITICAL RISK - Insufficient time"

def analyze_milestone(milestone, project_id):
    issues = get_milestone_issues(milestone['number'])
    estimate_map, time_spent_map = get_project_items_with_estimates(project_id)
    
    # Build parent-child relationships
    parent_to_children, child_to_parent = find_parent_child_relationships(issues)
    
    # Create issue lookup
    issue_lookup = {issue['number']: issue for issue in issues}
    
    # Categorize issues
    features = []
    tasks = []
    bugs = []
    all_assignees = set()
    
    for issue in issues:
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
    total_issues = len(issues)
    closed_issues = len([i for i in issues if i['state'] == 'closed'])
    open_issues = total_issues - closed_issues
    
    try:
        num_developers = int(input(f"How many developers are working on milestone '{milestone['title']}'? "))
    except ValueError:
        num_developers = len(all_assignees) if all_assignees else 1
    
    work_days_remaining = calculate_work_days(milestone.get('due_on'))
    
    print(f"\n{total_issues} total issues • {closed_issues} closed • {open_issues} Open")
    print(f"Features: {len(features)}")
    print(f"Tasks: {len(tasks)}")
    print(f"Bugs: {len(bugs)}")
    print()
    print(f"Assigned Users ({len(all_assignees)}): {', '.join(sorted(all_assignees)) if all_assignees else 'None'}")
    print(f"Developers: {num_developers} • Work days remaining: {work_days_remaining}")
    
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
        
        print(f"\nRequired hours per developer per day: {required_hours_per_dev_per_day:.1f}hr")
        print(f"Capacity utilization: {capacity_utilization:.0f}% (assuming 7h/day)")
        print(f"Risk Assessment: {risk_assessment}")
    else:
        print("\nRequired hours per developer per day: N/A")
        print("Capacity utilization: N/A")
        print("Risk Assessment: Unable to calculate")

def main():
    project_id = select_project()
    if not project_id:
        return
    
    milestones = get_milestones()
    if not milestones:
        print("No milestones found")
        return
    
    print("\nAvailable Milestones:")
    for i, milestone in enumerate(milestones, 1):
        due_date = milestone.get('due_on', 'Not set')[:10] if milestone.get('due_on') else 'Not set'
        print(f"{i}. {milestone['title']} (Due: {due_date})")
    
    try:
        choice = int(input("\nSelect milestone: ")) - 1
        selected_milestone = milestones[choice]
        print(f"\nMilestone Summary: {selected_milestone['title']}")
        print("=" * 50)
        analyze_milestone(selected_milestone, project_id)
    except (ValueError, IndexError):
        print("Invalid selection")

if __name__ == "__main__":
    main()
