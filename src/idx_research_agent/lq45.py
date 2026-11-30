from datetime import date

from idx_research_agent.insights import tanggal

VALID_FROM = date(2026, 11, 18)
VALID_UNTIL = date(2027, 1, 29)
# fmt: off
MEMBERS = (
    "AADI", "ADMR", "ADRO", "AKRA", "AMMN", "AMRT", "ANTM", "ASII", "BBCA", "BBNI",
    "BBRI", "BBTN", "BMRI", "BRPT", "BUMI", "CPIN", "DEWA", "ELSA", "EMTK", "ERAA",
    "ESSA", "EXCL", "GGRM", "GOTO", "HRTA", "ICBP", "INCO", "INDF", "INDY", "INKP",
    "ISAT", "ITMG", "JPFA", "KLBF", "MBMA", "MDKA", "MEDC", "PGAS", "PTBA", "PWON",
    "SMGR", "TLKM", "UNTR", "UNVR", "WIFI",
)
# fmt: on


def expired(today: date) -> bool:
    return today > VALID_UNTIL


def validity_note(today: date) -> str:
    if expired(today):
        return (
            f"Daftar ini hanya berlaku sampai {tanggal(VALID_UNTIL)}. "
            "Anggota LQ45 mungkin sudah berubah."
        )
    return f"{len(MEMBERS)} saham, berlaku {tanggal(VALID_FROM)} sampai {tanggal(VALID_UNTIL)}"
