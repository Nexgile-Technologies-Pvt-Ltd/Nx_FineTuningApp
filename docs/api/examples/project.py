"""Make a project with one model line: python project.py NAME "WHAT THE MODEL DOES" OWNER"""

from nx_api import call, run


def main(name, task, owner):
    project = call(
        "POST", "/projects", {"name": name, "business_unit": "Not given", "owner_name": owner}
    )
    line = call(
        "POST",
        f"/projects/{project['id']}/lines",
        {"name": name, "task_description": task, "owner_name": owner},
    )
    print("PROJECT_ID", project["id"])
    print("LINE_ID", line["id"])


run(main)
