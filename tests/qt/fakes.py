"""v7.10: selection API of the real Engine (selection, recent, select, forget ...) for the Qt fake engines.
A fake that mixes this in has ONE show already selected (their tests are about the tree, not the selection)."""


class SelectionMixin:
    selection = "show"
    forgotten = ()

    def selection_label(self):
        return "Renegade Immortal - Season 1" if self.selection else ""

    def recent(self):
        return [{"section": "show", "label": "Renegade Immortal - Season 1", "kinds": (), "remembered": True}]

    def select(self, section):
        self.selection = section
        return self.selection_label()

    def forget(self, section):
        self.forgotten = self.forgotten + (section,)
        return True

    def remembered(self, tmdb_id, season, title=""):
        return {}
