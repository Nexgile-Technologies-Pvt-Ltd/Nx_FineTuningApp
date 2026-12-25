"""Decide about what waits for a person: python decide.py PROJECT_ID approve|reject REASON

It shows each question first, with its evidence. The app stores the decision and the reason, the
same as when you decide on the screen.
"""

from nx_api import call, run


def main(project_id, answer, reason):
    waiting = call("GET", "/registry/gates", project_id=project_id, state="open")["items"]
    if not waiting:
        print("Nothing waits for a decision.")
    for one in waiting:
        gate = call("GET", f"/registry/gates/{one['id']}")
        print(gate["title"])
        for item in gate["evidence"]:
            print(f"  {item['label']}: {item['value']}")
        for problem in gate["problems"]:
            print(f"  Problem: {problem['reason']}")
        if input("Decide about this? [y/N] ").strip().lower() != "y":
            continue
        # `seen` says what you decided about. When something changed since, the app asks again.
        decision = {"seen": gate["seen"], "approve": answer == "approve", "reason": reason}
        print("Now:", call("POST", f"/registry/gates/{gate['id']}/decision", decision)["state"])


run(main)
