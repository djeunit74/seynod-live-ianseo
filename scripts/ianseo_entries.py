"""Read published ENA tables without depending on one column layout."""
import re
import unicodedata
from html import unescape
from html.parser import HTMLParser


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFD", str(value)).encode("ascii", "ignore").decode().lower())


def club_matches(club, keywords):
    codes = re.findall(r"\b\d{6,8}\b", club)
    return not keywords or any(
        key in codes if re.fullmatch(r"\d{6,8}", key) else normalized(key) in normalized(club)
        for key in keywords if normalized(key)
    )


class Rows(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.cells, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cells = []
        elif tag in ("td", "th") and self.cells is not None:
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.cells.append(re.sub(r"\s+", " ", unescape("".join(self.cell))).strip())
            self.cell = None
        elif tag == "tr" and self.cells is not None:
            self.rows.append(self.cells)
            self.cells = self.cell = None


ALIASES = {
    "name": ("athlete", "archer", "name", "nom", "nomprenom", "athletename"),
    "club": ("country", "nation", "club", "societe", "pays", "clubname"),
    "target": ("target", "cible", "targetno"),
    "category": ("class", "category", "categorie", "division", "cat"),
    "depart": ("session", "depart", "start", "departure"),
    "time": ("time", "heure", "horaire", "starttime"),
}


def detect_columns(cells):
    return {field: i for i, c in enumerate(cells) for field, labels in ALIASES.items() if normalized(c) in labels}


def has_entry_table(page):
    parser = Rows()
    parser.feed(page)
    return any("name" in detect_columns(row) for row in parser.rows)


def departure_time(value):
    """Recognize 12H, 8H30, 09:00, without guessing an unpublished time."""
    match = re.search(r"\b([01]?\d|2[0-3])(?:\s*[hH](?:([0-5]\d))?|:([0-5]\d))\b", value or "")
    if not match:
        return ""
    return f"{int(match.group(1)):02d}h{int(match.group(2) or match.group(3) or 0):02d}"


def extract_entries(page, keywords=()):
    parser = Rows()
    parser.feed(page)
    entries, columns, current_club = [], {}, ""
    for cells in parser.rows:
        if not cells:
            continue
        nonempty = [c for c in cells if c]
        if len(nonempty) == 1 and re.match(r"^\d{6,8}\s*-\s*.+", nonempty[0]):
            current_club = nonempty[0]
            columns = {}
            continue
        detected = detect_columns(cells)
        if "name" in detected:
            columns = detected
            if "club" in columns:
                current_club = ""
            continue
        layout = columns or ({"name": 0, "target": 1, "category": 2, "depart": 3} if current_club else {"name": 0, "target": 1, "club": 2, "category": 3, "depart": 4})
        def value(field):
            i = layout.get(field)
            return cells[i] if i is not None and i < len(cells) else ""
        name, club = value("name"), value("club") or current_club
        if len(cells) < 3 or not name or not club or re.match(r"^[-\d\s]+$", name) or not club_matches(club, keywords):
            continue
        depart = value("depart")
        entries.append({"name": name, "club": club, "target": value("target"), "category": value("category"), "session": value("category"), "depart": depart, "time": departure_time(value("time")) or departure_time(depart)})
    # Exact duplicate rows only; a second category, target or departure can
    # represent a real second registration by the same person.
    return list({tuple(e.values()): e for e in entries}.values())
