"""Pytest dependency control. Change only the protected behavior in the test interpreter."""
import os


def pytest_sessionstart(session):
    import griffe
    scenario = os.environ["CONC_SCENARIO"]
    if scenario == "breakage-labels":
        from griffe._internal import enumerations
        del griffe.breakage_labels
        del enumerations.breakage_labels
    elif scenario == "required-names":
        griffe.Parameter.is_required = property(lambda self: self.default is None)
        del griffe.Parameter.required
    else:
        original = griffe.LinesCollection.source_text

        def source_text(self, path):
            try:
                return original(self, path)
            except KeyError:
                return ""

        griffe.LinesCollection.source_text = source_text
