"""List the models that a new version can be compared with: python models.py LINE_ID"""

from nx_api import call, run


def main(line_id):
    for model in call("GET", f"/evaluation/lines/{line_id}")["models"]:
        place = "at its provider, which costs money" if model["hosted"] else "on this computer"
        print("MODEL_ID", model["model_id"], f"({model['name']}, {place})")


run(main)
