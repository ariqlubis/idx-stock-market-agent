from dataclasses import dataclass
from datetime import date

from idx_research_agent.insights import tanggal

# In the order they are shown.
YAHOO_TICKERS = {
    "IHSG": "^JKSE",
    "LQ45": "^JKLQ45",
    "IDX30": "IDX30.JK",
    "Kompas100": "KOMPAS100.JK",
    "JII": "^JKII",
    "ISSI": "ISSI.JK",
}


@dataclass(frozen=True)
class IndexList:
    """The stocks of an index, copied by hand from news reports."""

    name: str
    members: tuple[str, ...]
    valid_from: date
    valid_until: date

    def expired(self, today: date) -> bool:
        return today > self.valid_until

    def validity_note(self, today: date) -> str:
        if self.expired(today):
            return (
                f"Daftar ini hanya berlaku sampai {tanggal(self.valid_until)}. "
                f"Anggota {self.name} mungkin sudah berubah."
            )
        return (
            f"{len(self.members)} saham, berlaku {tanggal(self.valid_from)} "
            f"sampai {tanggal(self.valid_until)}"
        )


# IHSG and ISSI have hundreds of members, too many to load for a page: only their value is shown.
# fmt: off
_LQ45 = """
    AADI ADMR ADRO AKRA AMMN AMRT ANTM ASII BBCA BBNI BBRI BBTN BMRI BRPT BUMI CPIN DEWA ELSA EMTK
    ERAA ESSA EXCL GGRM GOTO HRTA ICBP INCO INDF INDY INKP ISAT ITMG JPFA KLBF MBMA MDKA MEDC PGAS
    PTBA PWON SMGR TLKM UNTR UNVR WIFI
"""
# August to October list, with ISAT and PTBA in and PGEO and UNVR out.
_IDX30 = """
    AADI ADMR ADRO AMRT ANTM ASII BBCA BBNI BBRI BMRI BRPT BUMI CPIN DEWA EMTK GOTO ICBP INCO INDF
    INKP ISAT JPFA KLBF MBMA MDKA MEDC PGAS PTBA TLKM UNTR
"""
# Unchanged by the minor review of 2 November 2026.
_KOMPAS100 = """
    AADI ACES ADMR ADRO AKRA AMMN AMRT ANTM ARCI ARTO ASII BBCA BBNI BBRI BBTN BBYB BFIN BIPI BKSL
    BMRI BNBR BRIS BRMS BRPT BSDE BUKA BULL BUMI BUVA CBDK CMRY COIN CPIN CTRA CUAN DEWA DSNG ELSA
    EMAS EMTK ENRG ERAA ESSA EXCL GGRM GOTO HEAL HRTA HRUM ICBP IMPC INCO INDF INDY INET INKP ISAT
    ITMG JPFA JSMR KIJA KLBF KPIG LSIP MAPA MAPI MBMA MDKA MEDC MIKA MINA MYOR NCKL PANI PGAS PGEO
    PNLF PSAB PTBA PTRO PWON RAJA RATU RMKE SCMA SGER SMGR SMIL SMRA SSIA TAPG TINS TLKM TOBA TOWR
    TPIA UNTR UNVR WIFI WIRG
"""
# June to November list, with AMMN, INCO and TINS in and BRIS, MEDC and RATU out.
_JII = """
    AADI ADMR ADRO AMMN ANTM ARCI BKSL BRMS BUMI CPIN DEWA ENRG EXCL ICBP INCO INDF INKP JPFA KLBF
    MBMA MDKA PGAS PTBA RAJA TINS TLKM TPIA UNTR UNVR WIFI
"""
# fmt: on
LISTS = {
    index.name: index
    for index in (
        IndexList("LQ45", tuple(_LQ45.split()), date(2026, 11, 18), date(2027, 1, 29)),
        IndexList("IDX30", tuple(_IDX30.split()), date(2026, 11, 2), date(2027, 1, 29)),
        IndexList("Kompas100", tuple(_KOMPAS100.split()), date(2026, 8, 3), date(2027, 1, 29)),
        IndexList("JII", tuple(_JII.split()), date(2026, 12, 1), date(2027, 5, 31)),
    )
}
LQ45 = LISTS["LQ45"]
ALL_MEMBERS = tuple(sorted({symbol for index in LISTS.values() for symbol in index.members}))


def indices_of(symbol: str) -> list[str]:
    return [index.name for index in LISTS.values() if symbol in index.members]
