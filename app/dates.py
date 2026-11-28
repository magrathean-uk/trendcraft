# The one way a date is written anywhere in the portal: "15 Nov 2026" in registers and figures,
# "15 November 2026" inside a sentence. Routes call these so every page, figure and email draft agrees.
# Times are written separately, always on the 24-hour clock.
SHORT_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MISSING = "\u2013"  # the one sign for a value not recorded, on every page: an en dash
LONG_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")


def short_date(value):
    """"15 Nov 2026"; the words never break apart. MISSING when there is no date."""
    return f"{value.day}\u00a0{SHORT_MONTHS[value.month - 1]}\u00a0{value.year}" if value else MISSING


def long_date(value):
    """"15 November 2026", for running sentences. MISSING when there is no date."""
    return f"{value.day} {LONG_MONTHS[value.month - 1]} {value.year}" if value else MISSING


def short_date_clock(value):
    """"15 Nov 2026 14:05" for a datetime already in UK time; nothing breaks between date and time."""
    return f"{short_date(value)}\u00a0{value:%H:%M}"
