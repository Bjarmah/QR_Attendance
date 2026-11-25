"""Builds roster-template.xlsx / .csv for the class roster upload."""
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.worksheet.datavalidation import DataValidation

FONT = "Arial"
LAST_ROW = 301            # room for 300 students; the importer reads any number of rows
FILL_TO = 122             # shaded entry area: rows 3-122 (about a class of 120)

wb = Workbook()
ws = wb.active
ws.title = "Roster"

head_fill = PatternFill("solid", fgColor="D9E1F2")
entry_fill = PatternFill("solid", fgColor="FFF9DB")
thin = Side(style="thin", color="B7BDC7")

for col, text in enumerate(["Index number", "Student name"], start=1):
    c = ws.cell(row=1, column=col, value=text)
    c.font = Font(name=FONT, bold=True, size=11)
    c.fill = head_fill
    c.border = Border(bottom=thin)
    c.alignment = Alignment(vertical="center")

# One example row showing the expected format (the importer ignores it).
ws["A2"], ws["B2"] = "PS/MCS/26/0000", "Example Student - delete this row"
for ref in ("A2", "B2"):
    ws[ref].font = Font(name=FONT, italic=True, color="7F7F7F")

for r in range(3, LAST_ROW + 1):
    for col in (1, 2):
        c = ws.cell(row=r, column=col)
        c.font = Font(name=FONT, size=11)
        if r <= FILL_TO:
            c.fill = entry_fill
for r in range(2, LAST_ROW + 1):
    ws.cell(row=r, column=1).number_format = "@"     # keep index numbers as text
    ws.cell(row=r, column=2).number_format = "@"

dv = DataValidation(type="custom", formula1=f"COUNTIF($A$2:$A${LAST_ROW},A3)=1",
                    allow_blank=True, showErrorMessage=True, errorStyle="stop",
                    errorTitle="Duplicate index number",
                    error="This index number is already in the list.")
dv.add(f"A3:A{LAST_ROW}")
ws.add_data_validation(dv)

ws.column_dimensions["A"].width = 22
ws.column_dimensions["B"].width = 40
ws.freeze_panes = "A2"
ws.row_dimensions[1].height = 22

# ---- legend / instructions
guide = wb.create_sheet("How to fill")
rows = [
    ("How to fill in the class roster", None),
    ("", None),
    ("Cells to edit", "Sheet \"Roster\", columns A and B, from row 3 down (the shaded cells)."),
    ("Index number", "One per student, exactly as the student will type it. Capital letters and spaces "
                     "do not matter (ps/mcs/26/0001 matches PS/MCS/26/0001), but the characters must."),
    ("Student name", "The name you want to see on the Excel attendance sheet."),
    ("Example row", "Row 2 shows the format. Delete it. If you forget, the app ignores it."),
    ("Rules", "One row per student. No blank rows needed. Keep the sheet name \"Roster\" and keep "
              "the two columns in this order. Anything in columns C onward is ignored, so you can "
              "keep your own notes there."),
    ("Who can register", "Only students on this list can register and sign in. If someone cannot "
                         "register, check their index number here first."),
    ("Uploading", "Dashboard > Class roster > choose this file > Upload roster. You can also save "
                  "the Roster sheet as CSV (UTF-8) and upload that."),
    ("Changing it later", "Upload the file again at any time. New students are added, changed names are "
                          "updated, and existing PINs are kept."),
]
for r, (a, b) in enumerate(rows, start=1):
    guide.cell(row=r, column=1, value=a)
    if b:
        guide.cell(row=r, column=2, value=b)
    guide.cell(row=r, column=1).font = Font(name=FONT, bold=True, size=14 if r == 1 else 11)
    guide.cell(row=r, column=2).font = Font(name=FONT, size=11)
    guide.cell(row=r, column=2).alignment = Alignment(wrap_text=True, vertical="top")
    guide.cell(row=r, column=1).alignment = Alignment(vertical="top")
guide.column_dimensions["A"].width = 22
guide.column_dimensions["B"].width = 90

wb.save("roster-template.xlsx")

with open("roster-template.csv", "w", encoding="utf-8-sig", newline="") as f:
    f.write("Index number,Student name\r\n")
print("saved")
