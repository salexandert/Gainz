from flask import Blueprint


blueprint = Blueprint(
    "results_blueprint",
    __name__,
    url_prefix="/results",
    template_folder="templates",
)

