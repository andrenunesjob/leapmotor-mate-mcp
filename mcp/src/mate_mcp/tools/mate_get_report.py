import db_reader as mate

from ..results import Error, ToolError
from .mate_get_statistics import definition, scoped


DEFINITION = definition("mate_get_report", "Read a local monthly report. Cloud driving comparisons are unavailable.",
                        {"month": {"type": "string", "pattern": "^[0-9]{4}-(0[1-9]|1[0-2])$"}})


def _report(target, args, now):
    if args["view"] == "driving":
        raise ToolError(Error.UNSUPPORTED_CAPABILITY)
    current = now.astimezone(mate._local_tz()).strftime("%Y-%m")
    month = args.get("month", current)
    report = mate.get_monthly_report(month)
    # The browser can fall back to another month. An explicit agent target cannot.
    if report.get("month") != month:
        return {"month": month, "has_data": False}
    totals = {k: v for k, v in report["cur"].items() if not k.startswith("_")}
    return dict(month=month, has_data=not report["month_empty"], in_progress=month == current,
                totals=totals, deltas=report["deltas"], price_coverage=report["price_cov"],
                daily=report["daily"][:now.astimezone(mate._local_tz()).day if month == current else None])


def invoke(app, scope, principal, arguments):
    return scoped(app, arguments, _report)
