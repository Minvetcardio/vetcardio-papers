#!/usr/bin/env python3
'''VetCardio Papers PubMed collector — slightly stricter filter.

수집 대상:
1. 지정 저널의 개·고양이 심장 관련 논문
2. 추적 연구자가 저자인 개·고양이 심장 관련 논문

이 버전은 heart rate, shock, blood pressure, generic ultrasound처럼
비심장 논문에서도 흔히 나오는 표현 하나만으로는 논문을 포함하지 않습니다.
'''

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable
import xml.etree.ElementTree as ET

import requests
from citation_counts import enrich_citations
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from university_affiliations import (
    VERSION as UNIVERSITY_FILTER_VERSION,
    match_universities, parse_affiliations, university_catalog,
)


OUTPUT = Path(__file__).resolve().parent / "papers.json"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
NCBI_API_KEY = os.getenv("NCBI_API_KEY", "").strip()
NCBI_EMAIL = os.getenv("NCBI_EMAIL", "").strip()
AUTHOR_SCOPE_VERSION = "2026-07-22-all-dog-cat-papers"
AUTHOR_LIST_VERSION = "2026-07-24-etienne-cote"
JOURNAL_LIST_VERSION = "2026-08-26-major-journal-filter-jvc-integrated"
JVC_EARLY_ONLINE_VERSION = "2026-08-26-sciencedirect-rss"
JVC_RSS_URL = "https://rss.sciencedirect.com/publication/science/17602734"
JVC_PUBLICATION_TRACKING_VERSION = "2026-09-22-doi-transition-v1"
CROSSREF_WORKS_URL = "https://api.crossref.org/works"
FORMAL_PUBLICATION_HIGHLIGHT_DAYS = 7
COLLECTION_TRACKING_VERSION = "2026-10-09-first-collected-v1"


TRACKED_JOURNALS = {
    "Frontiers in Veterinary Science": "Front Vet Sci",
    "BMC Veterinary Research": "BMC Vet Res",
    "The Veterinary Journal": "Vet J",
    "Animals": "Animals (Basel)",
    "Veterinary Sciences": "Vet Sci",
    "Journal of Veterinary Cardiology": "J Vet Cardiol",
    "Journal of Veterinary Emergency and Critical Care":
        "J Vet Emerg Crit Care (San Antonio)",
    "Journal of Veterinary Internal Medicine": "J Vet Intern Med",
    "Veterinary Radiology & Ultrasound": "Vet Radiol Ultrasound",
    "Journal of the American Veterinary Medical Association":
        "J Am Vet Med Assoc",
    "American Journal of Veterinary Research": "Am J Vet Res",
    "Journal of Veterinary Pharmacology and Therapeutics":
        "J Vet Pharmacol Ther",
    "Journal of Feline Medicine and Surgery": "J Feline Med Surg",
    "Veterinary Quarterly": "Vet Q",
    "Journal of Small Animal Practice": "J Small Anim Pract",
}


TRACKED_AUTHORS = {
    "Marisa K. Ames": [("Ames", "MK")],
    "Lance C. Visser": [("Visser", "LC")],
    "Brian A. Scansen": [("Scansen", "BA")],
    "E. Christopher Orton": [("Orton", "EC")],
    "Brianna M. Potter": [("Potter", "BM")],
    "Joshua A. Stern": [("Stern", "JA")],
    "Mark A. Oyama": [("Oyama", "MA")],
    "Joanna L. Kaplan": [("Kaplan", "JL")],
    "Tommaso Vezzosi": [("Vezzosi", "T")],
    "Gerhard Wess": [("Wess", "G")],
    "Mark Rishniw": [("Rishniw", "M")],
    "Virginia Luis Fuentes": [
        ("Luis Fuentes", "V"),
        ("Luis-Fuentes", "V"),
    ],
    "Jens Häggström": [("Haggstrom", "J")],
    "Kathryn M. Meurs": [("Meurs", "KM")],
    "Darcy B. Adin": [("Adin", "DB")],
    "Roberto A. Santilli": [("Santilli", "RA")],
    "Romain Pariaut": [("Pariaut", "R")],
    "N. Sydney Moïse": [("Moise", "NS")],
    "Ashley B. Saunders": [("Saunders", "AB")],
    "Michele Borgarelli": [("Borgarelli", "M")],
    "Claudio Maria Bussadori": [
        ("Bussadori", "CM"),
        ("Bussadori", "C"),
    ],
    "John D. Bonagura": [
        ("Bonagura", "JD"),
        ("Bonagura", "J"),
    ],
    "Étienne Côté": [
        ("Cote", "E"),
        ("Côté", "E"),
    ],
}


SPECIES_QUERY = r'''
(
  "Dogs"[Mesh] OR "Cats"[Mesh]
  OR dog[Title/Abstract] OR dogs[Title/Abstract] OR canine[Title/Abstract]
  OR cat[Title/Abstract] OR cats[Title/Abstract] OR feline[Title/Abstract]
)
'''


# 너무 넓은 Heart[Mesh], Cardiovascular Diseases[Mesh],
# heart[tiab], cardiac[tiab], cardiovascular[tiab]는 제거했습니다.
CARDIO_QUERY = r'''
(
  "Heart Diseases"[Mesh]
  OR "Cardiomyopathies"[Mesh]
  OR "Heart Failure"[Mesh]
  OR "Arrhythmias, Cardiac"[Mesh]
  OR "Heart Valve Diseases"[Mesh]
  OR "Pulmonary Hypertension"[Mesh]
  OR "Heart Defects, Congenital"[Mesh]
  OR "Pericardial Diseases"[Mesh]
  OR "Echocardiography"[Mesh]
  OR "Electrocardiography"[Mesh]

  OR "myxomatous mitral"[Title/Abstract]
  OR "degenerative mitral"[Title/Abstract]
  OR "mitral regurgitation"[Title/Abstract]
  OR cardiomyopath*[Title/Abstract]
  OR "heart failure"[Title/Abstract]
  OR arrhythm*[Title/Abstract]
  OR "atrial fibrillation"[Title/Abstract]
  OR "ventricular tachycardia"[Title/Abstract]
  OR "atrioventricular block"[Title/Abstract]
  OR pacemaker[Title/Abstract]
  OR "pulmonary hypertension"[Title/Abstract]
  OR echocardiograph*[Title/Abstract]
  OR electrocardiograph*[Title/Abstract]
  OR holter[Title/Abstract]
  OR "patent ductus arteriosus"[Title/Abstract]
  OR "pulmonic stenosis"[Title/Abstract]
  OR "pulmonary stenosis"[Title/Abstract]
  OR "subaortic stenosis"[Title/Abstract]
  OR "ventricular septal defect"[Title/Abstract]
  OR "atrial septal defect"[Title/Abstract]
  OR pericard*[Title/Abstract]
  OR "cardiac tamponade"[Title/Abstract]
  OR "left atrial"[Title/Abstract]
  OR "right atrial"[Title/Abstract]
  OR "ventricular function"[Title/Abstract]
  OR "cardiac troponin"[Title/Abstract]
  OR "natriuretic peptide"[Title/Abstract]
  OR "NT-proBNP"[Title/Abstract]
  OR heartworm[Title/Abstract]
  OR dirofilaria[Title/Abstract]
)
'''


NOT_HUMAN_ONLY = 'NOT ("Humans"[Mesh] NOT "Animals"[Mesh])'


TITLE_CORE_PATTERNS = [
    r"\bmmvd\b",
    r"myxomatous mitral",
    r"degenerative mitral",
    r"mitral regurgitation",
    r"mitral valve",
    r"tricuspid valve",
    r"aortic valve",
    r"pulmonic valve",
    r"pulmonary valve",
    r"cardiomyopath",
    r"\bhcm\b",
    r"\bdcm\b",
    r"heart failure",
    r"congestive heart",
    r"cardiac failure",
    r"arrhythm",
    r"atrial fibrillation",
    r"ventricular tachy",
    r"supraventricular tachy",
    r"bradyarrhythm",
    r"atrioventricular block",
    r"heart block",
    r"pacemaker",
    r"pulmonary hypertension",
    r"echocardiograph",
    r"electrocardiograph",
    r"\bholter\b",
    r"patent ductus arteriosus",
    r"\bpda\b",
    r"pulmonic stenosis",
    r"pulmonary stenosis",
    r"subaortic stenosis",
    r"ventricular septal defect",
    r"atrial septal defect",
    r"tetralogy of fallot",
    r"cor triatriatum",
    r"tricuspid dysplasia",
    r"pericard",
    r"cardiac tamponade",
    r"left atrial",
    r"right atrial",
    r"left ventricular",
    r"right ventricular",
    r"ventricular function",
    r"cardiac function",
    r"balloon valvuloplasty",
    r"mitral valve repair",
    r"edge-to-edge",
    r"heartworm",
    r"dirofilaria",
    r"caval syndrome",
    r"feline arterial thromboembol",
    r"cardiogenic",
]


TITLE_SUPPORT_PATTERNS = [
    r"\bcardiac\b",
    r"\bheart\b",
    r"\bcardiovascular\b",
    r"troponin",
    r"natriuretic peptide",
    r"nt-probnp",
    r"\bbnp\b",
    r"pimobendan",
    r"furosemide",
    r"torsemide",
    r"spironolactone",
    r"benazepril",
    r"enalapril",
    r"atenolol",
    r"sotalol",
    r"clopidogrel",
    r"point-of-care ultrasound",
    r"\bpocus\b",
    r"transcatheter",
    r"catheterization",
]


ABSTRACT_CORE_PATTERNS = [
    r"myxomatous mitral",
    r"degenerative mitral",
    r"mitral regurgitation",
    r"mitral valve disease",
    r"cardiomyopath",
    r"heart failure",
    r"congestive heart",
    r"arrhythm",
    r"atrial fibrillation",
    r"ventricular tachy",
    r"atrioventricular block",
    r"pacemaker",
    r"pulmonary hypertension",
    r"echocardiograph",
    r"electrocardiograph",
    r"\bholter\b",
    r"patent ductus arteriosus",
    r"pulmonic stenosis",
    r"pulmonary stenosis",
    r"subaortic stenosis",
    r"ventricular septal defect",
    r"atrial septal defect",
    r"pericardial effusion",
    r"cardiac tamponade",
    r"left atrial",
    r"right atrial",
    r"left ventricular",
    r"right ventricular",
    r"ventricular function",
    r"cardiac function",
    r"cardiac remodeling",
    r"cardiac remodelling",
    r"heartworm",
    r"dirofilaria",
    r"feline arterial thromboembol",
    r"atrial thrombus",
    r"cardiogenic",
]


NONCARDIAC_TITLE_PATTERNS = [
    r"neuromyopath",
    r"neurolog",
    r"spinal",
    r"septic shock",
    r"\bsepsis\b",
    r"quadratus lumborum",
    r"abdominal surgery",
    r"regional anesthesia",
    r"regional anaesthesia",
    r"nerve block",
    r"analgesi",
    r"orthopedic",
    r"orthopaedic",
    r"renal disease",
    r"kidney disease",
    r"chronic kidney",
    r"urinary",
    r"gastrointestinal",
    r"enteropath",
    r"hepat",
    r"dermat",
    r"neoplas",
    r"tumor",
    r"tumour",
    r"oncolog",
    r"pneumonia",
]


STRONG_CARDIAC_MESH = {
    "heart diseases",
    "cardiomyopathies",
    "heart failure",
    "arrhythmias, cardiac",
    "heart valve diseases",
    "pulmonary hypertension",
    "heart defects, congenital",
    "pericardial diseases",
    "echocardiography",
    "electrocardiography",
}


TOPIC_PATTERNS = {
    "MMVD / Mitral Valve": [
        r"\bmmvd\b", r"myxomatous mitral", r"degenerative mitral",
        r"mitral regurgitation", r"mitral valve",
    ],
    "Cardiomyopathy": [
        r"cardiomyopath", r"\bhcm\b", r"\bdcm\b",
        r"myocardial thickening",
    ],
    "Pulmonary Hypertension": [
        r"pulmonary hypertension", r"pulmonary arterial hypertension",
        r"\bpah\b",
    ],
    "Arrhythmia": [
        r"arrhythm", r"atrial fibrillation", r"ventricular tachy",
        r"supraventricular tachy", r"heart block",
        r"atrioventricular block", r"pacemaker",
    ],
    "Congenital Heart Disease": [
        r"congenital heart", r"patent ductus", r"\bpda\b",
        r"pulmonic stenosis", r"pulmonary stenosis",
        r"subaortic stenosis", r"ventricular septal defect",
        r"atrial septal defect", r"tetralogy of fallot",
        r"cor triatriatum", r"tricuspid dysplasia",
    ],
    "Heart Failure": [
        r"heart failure", r"congestive heart", r"cardiogenic edema",
        r"cardiogenic pulmonary edema",
    ],
    "Pericardial Disease": [
        r"pericard", r"cardiac tamponade",
    ],
    "Systemic Hypertension": [
        r"systemic hypertension", r"arterial hypertension",
    ],
    "Cardiac Thromboembolism": [
        r"feline arterial thromboembol", r"atrial thrombus",
        r"left atrial thrombus", r"cardiogenic thromboembol",
    ],
    "Heartworm": [
        r"heartworm", r"dirofilaria", r"caval syndrome",
    ],
    "Echocardiography": [
        r"echocardiograph", r"speckle.?tracking",
        r"left atrial volume", r"right atrial",
        r"left ventricular", r"right ventricular",
    ],
    "ECG / Holter": [
        r"electrocardiograph", r"\becg\b", r"\bekg\b", r"holter",
    ],
    "Intervention / Surgery": [
        r"transcatheter", r"device occlusion",
        r"balloon valvuloplasty", r"cardiac surgery",
        r"mitral valve repair", r"edge-to-edge",
    ],
    "Biomarkers": [
        r"cardiac troponin", r"natriuretic peptide",
        r"nt-probnp", r"\bbnp\b",
    ],
    "Pharmacology": [
        r"pimobendan", r"furosemide", r"torsemide",
        r"spironolactone", r"benazepril", r"enalapril",
        r"atenolol", r"sotalol", r"clopidogrel",
    ],
    "Cardiac Emergency / CPR": [
        r"cardiac arrest", r"cardiopulmonary resuscitation", r"\bcpr\b",
    ],
}


MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5,
    "Jun": 6, "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10,
    "Nov": 11, "Dec": 12,
}


def make_session() -> requests.Session:
    retry = Retry(
        total=5,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(("GET", "POST")),
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = (
        "vetcardio-papers/1.1 (GitHub Actions)"
    )
    return session


SESSION = make_session()


def common_params() -> dict[str, str]:
    params = {"tool": "vetcardio_papers"}
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY
    if NCBI_EMAIL:
        params["email"] = NCBI_EMAIL
    return params


def pause() -> None:
    time.sleep(0.12 if NCBI_API_KEY else 0.38)


def normalize(query: str) -> str:
    return re.sub(r"\s+", " ", query).strip()


def text_of(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return html.unescape("".join(element.itertext())).strip()


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def has_pattern(text: str, patterns: list[str]) -> bool:
    return any(re.search(pattern, text, re.I) for pattern in patterns)


def count_patterns(text: str, patterns: list[str]) -> int:
    return sum(
        1 for pattern in patterns
        if re.search(pattern, text, re.I)
    )


def is_relevant(
    title: str,
    abstract: str,
    mesh_terms: list[str],
) -> bool:
    title_core = has_pattern(title, TITLE_CORE_PATTERNS)
    title_support = has_pattern(title, TITLE_SUPPORT_PATTERNS)
    abstract_core_count = count_patterns(
        abstract, ABSTRACT_CORE_PATTERNS
    )
    mesh_core = bool(
        {term.lower() for term in mesh_terms} & STRONG_CARDIAC_MESH
    )
    noncardiac_title = has_pattern(
        title, NONCARDIAC_TITLE_PATTERNS
    )

    if noncardiac_title and not title_core:
        return False
    if title_core:
        return True
    if title_support and abstract_core_count >= 1:
        return True
    if mesh_core and abstract_core_count >= 1:
        return True
    if abstract_core_count >= 2:
        return True
    return False


def esearch(query: str) -> list[str]:
    query = normalize(query)

    response = SESSION.post(
        f"{EUTILS}/esearch.fcgi",
        data={
            **common_params(),
            "db": "pubmed",
            "term": query,
            "retmode": "json",
            "retmax": "0",
        },
        timeout=60,
    )
    response.raise_for_status()

    count = int(response.json()["esearchresult"]["count"])
    print(f"검색 후보: {count:,}개")

    ids: list[str] = []
    page_size = 5000

    for start in range(0, count, page_size):
        response = SESSION.post(
            f"{EUTILS}/esearch.fcgi",
            data={
                **common_params(),
                "db": "pubmed",
                "term": query,
                "retmode": "json",
                "retstart": str(start),
                "retmax": str(page_size),
                "sort": "pub date",
            },
            timeout=90,
        )
        response.raise_for_status()
        ids.extend(response.json()["esearchresult"]["idlist"])
        pause()

    return list(dict.fromkeys(ids))


def efetch(pmids: list[str]) -> Iterable[ET.Element]:
    batch_size = 200

    for start in range(0, len(pmids), batch_size):
        batch = pmids[start:start + batch_size]

        response = SESSION.post(
            f"{EUTILS}/efetch.fcgi",
            data={
                **common_params(),
                "db": "pubmed",
                "id": ",".join(batch),
                "retmode": "xml",
            },
            timeout=120,
        )
        response.raise_for_status()

        root = ET.fromstring(response.content)
        yield from root.findall("./PubmedArticle")

        print(
            f"수집: {min(start + batch_size, len(pmids)):,}"
            f"/{len(pmids):,}"
        )
        pause()


def parse_date(article: ET.Element) -> tuple[str, str]:
    article_date = article.find(".//Article/ArticleDate")

    if article_date is not None:
        year = text_of(article_date.find("Year"))
        month = text_of(article_date.find("Month")).zfill(2) or "01"
        day = text_of(article_date.find("Day")).zfill(2) or "01"

        if year:
            return f"{year}-{month}-{day}", f"{year}-{month}-{day}"

    pub_date = article.find(".//JournalIssue/PubDate")

    if pub_date is not None:
        medline = text_of(pub_date.find("MedlineDate"))
        year = text_of(pub_date.find("Year"))

        if not year and medline:
            match = re.search(r"(19|20)\d{2}", medline)
            year = match.group(0) if match else ""

        if year:
            month_text = text_of(pub_date.find("Month"))
            month = (
                int(month_text)
                if month_text.isdigit()
                else MONTHS.get(month_text, 1)
            )
            day_text = text_of(pub_date.find("Day"))
            day = int(day_text) if day_text.isdigit() else 1
            return (
                f"{year}-{month:02d}-{day:02d}",
                medline or f"{year}-{month:02d}",
            )

    return "0000-01-01", "날짜 정보 없음"


def parse_authors(
    article: ET.Element,
) -> tuple[list[dict[str, str]], str]:
    rows: list[dict[str, str]] = []
    names: list[str] = []

    for author in article.findall(".//Article/AuthorList/Author"):
        collective = text_of(author.find("CollectiveName"))

        if collective:
            rows.append({
                "last": collective,
                "fore": "",
                "initials": "",
            })
            names.append(collective)
            continue

        last = text_of(author.find("LastName"))
        fore = text_of(author.find("ForeName"))
        initials = text_of(author.find("Initials"))

        if last:
            rows.append({
                "last": last,
                "fore": fore,
                "initials": initials,
            })
            names.append(clean(f"{fore or initials} {last}"))

    return rows, ", ".join(names)


def normalize_author_name(value: str) -> str:
    """성의 악센트, 하이픈, 공백 차이를 무시하여 비교합니다."""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z]", "", ascii_text.casefold())


def matched_authors(
    rows: list[dict[str, str]],
) -> list[str]:
    matches: list[str] = []

    for display_name, aliases in TRACKED_AUTHORS.items():
        for target_last, target_initials in aliases:
            target_last_normalized = normalize_author_name(target_last)

            for author in rows:
                author_initials = re.sub(
                    r"[^A-Za-z]", "", author["initials"]
                ).upper()

                if (
                    normalize_author_name(author["last"])
                    == target_last_normalized
                    and author_initials.startswith(
                        target_initials.upper()
                    )
                ):
                    matches.append(display_name)
                    break

            if display_name in matches:
                break

    return matches


def classify_species(text: str, mesh_terms: list[str]) -> str:
    combined = f"{text} {' '.join(mesh_terms)}".lower()

    dog = (
        bool(re.search(r"\b(dog|dogs|canine|canines)\b", combined))
        or "dogs" in mesh_terms
    )
    cat = (
        bool(re.search(r"\b(cat|cats|feline|felines)\b", combined))
        or "cats" in mesh_terms
    )

    if dog and cat:
        return "Both"
    if dog:
        return "Canine"
    if cat:
        return "Feline"
    return "Unclear"


def classify_topics(text: str) -> list[str]:
    topics = [
        topic
        for topic, patterns in TOPIC_PATTERNS.items()
        if has_pattern(text, patterns)
    ]
    return topics or ["Other Veterinary Medicine"]


def parse_article(
    node: ET.Element,
    journal_pmids: set[str],
    author_pmids: set[str],
) -> dict | None:
    pmid = text_of(node.find(".//MedlineCitation/PMID"))
    title = clean(text_of(node.find(".//Article/ArticleTitle")))

    if not pmid or not title:
        return None

    abstract_parts: list[str] = []

    for item in node.findall(".//Article/Abstract/AbstractText"):
        label = item.attrib.get("Label", "").strip()
        value = clean(text_of(item))
        if value:
            abstract_parts.append(
                f"{label}: {value}" if label else value
            )

    abstract = "\n".join(abstract_parts)

    mesh_terms = [
        clean(text_of(item)).lower()
        for item in node.findall(
            ".//MeshHeading/DescriptorName"
        )
    ]

    author_rows, author_text = parse_authors(node)
    tracked = matched_authors(author_rows)
    affiliations = parse_affiliations(node)

    # 지정 저널 경로는 심장 관련성 필터를 적용합니다.
    # 추적 연구자 경로는 개·고양이 논문이면 비심장 논문도 포함합니다.
    is_tracked_author_paper = (
        pmid in author_pmids and bool(tracked)
    )
    if (
        not is_tracked_author_paper
        and not is_relevant(title, abstract, mesh_terms)
    ):
        return None

    journal = (
        clean(text_of(node.find(".//Article/Journal/Title")))
        or clean(text_of(node.find(
            ".//MedlineJournalInfo/MedlineTA"
        )))
    )

    volume = clean(text_of(node.find(".//JournalIssue/Volume")))
    issue = clean(text_of(node.find(".//JournalIssue/Issue")))
    pages = clean(text_of(node.find(".//Pagination/MedlinePgn")))

    sort_date, publication_date = parse_date(node)
    doi = ""
    pmcid = ""

    for article_id in node.findall(
        ".//PubmedData/ArticleIdList/ArticleId"
    ):
        id_type = article_id.attrib.get("IdType")
        if id_type == "doi":
            doi = text_of(article_id)
        elif id_type == "pmc":
            pmcid = text_of(article_id)

    classification_text = " ".join([
        title,
        abstract,
        journal,
        " ".join(mesh_terms),
    ])

    return {
        "pmid": pmid,
        "title": title,
        "authors_text": author_text,
        "affiliations": affiliations,
        "universities": match_universities(affiliations),
        "journal": journal,
        "publication_date": publication_date,
        "sort_date": sort_date,
        "volume": volume,
        "issue": issue,
        "pages": pages,
        "abstract": abstract,
        "doi": doi,
        "pmcid": pmcid,
        "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        "species": classify_species(
            classification_text, mesh_terms
        ),
        "topics": classify_topics(classification_text),
        "selected_journal": pmid in journal_pmids,
        "matched_authors": tracked,
        "article_in_press": False,
        "publisher_formal": bool(volume),
        "source_type": "pubmed",
        "article_url": "",
    }



def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def rss_value(
    item: ET.Element,
    *names: str,
) -> str:
    wanted = {name.lower() for name in names}

    for element in item.iter():
        if local_name(element.tag) not in wanted:
            continue

        value = clean(text_of(element))
        if value:
            return value

        href = element.attrib.get("href", "").strip()
        if href:
            return href

    return ""


def strip_markup(value: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", value)
    return clean(html.unescape(without_tags))


def normalize_doi(value: str) -> str:
    value = clean(value).lower()
    value = re.sub(
        r"^https?://(?:dx\.)?doi\.org/",
        "",
        value,
    )
    value = re.sub(r"^doi:\s*", "", value)
    return value.rstrip(" .")


def doi_from_text(value: str) -> str:
    match = re.search(
        r"\b10\.\d{4,9}/[-._;()/:a-z0-9]+\b",
        value,
        re.I,
    )
    return normalize_doi(match.group(0)) if match else ""


def normalize_title(value: str) -> str:
    value = unicodedata.normalize("NFKD", clean(value)).casefold()
    value = "".join(
        character for character in value
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def extract_pii(value: str) -> str:
    match = re.search(r"/pii/([A-Z0-9]+)", value, re.I)
    return match.group(1).upper() if match else ""


def is_jvc_paper(paper: dict) -> bool:
    journal = str(paper.get("journal", "")).casefold()
    return (
        "journal of veterinary cardiology" in journal
        or "j vet cardiol" in journal
    )


def has_formal_bibliography(paper: dict) -> bool:
    """JVC의 권 배정 또는 PubMed 정식 서지정보가 있으면 정식본입니다."""
    if not is_jvc_paper(paper):
        return False
    if paper.get("publisher_formal"):
        return True
    return bool(
        clean(str(paper.get("volume", "")))
        and (
            clean(str(paper.get("issue", "")))
            or clean(str(paper.get("pages", "")))
        )
    )


def load_previous_papers() -> list[dict]:
    if not OUTPUT.exists():
        return []

    try:
        data = json.loads(OUTPUT.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(
            f"경고: 기존 papers.json 상태를 읽지 못했습니다: {error}",
            file=sys.stderr,
        )
        return []

    papers = data.get("papers", []) if isinstance(data, dict) else []
    papers = [paper for paper in papers if isinstance(paper, dict)]
    history_path = OUTPUT.with_name("collection_dates.json")
    if history_path.exists():
        history = json.loads(history_path.read_text(encoding="utf-8"))
        dates = {
            f"pmid:{key}" if isinstance(key, int) else key: timestamp
            for timestamp, keys in history.get("batches", {}).items()
            for key in keys
        }
        for paper in papers:
            if paper.get("first_collected_at"):
                continue
            for kind, value in collection_identity_keys(paper):
                if f"{kind}:{value}" in dates:
                    paper["first_collected_at"] = dates[f"{kind}:{value}"]
                    break
    return papers


def paper_indexes(
    papers: list[dict],
) -> tuple[dict[str, dict], dict[str, dict], dict[str, dict]]:
    by_doi: dict[str, dict] = {}
    by_title: dict[str, dict] = {}
    by_pii: dict[str, dict] = {}

    for paper in papers:
        doi = normalize_doi(str(paper.get("doi", "")))
        title = normalize_title(str(paper.get("title", "")))
        pii = clean(str(paper.get("pii", ""))).upper()
        pii = pii or extract_pii(str(paper.get("article_url", "")))

        if doi:
            by_doi[doi] = paper
        if title:
            by_title[title] = paper
        if pii:
            by_pii[pii] = paper

    return by_doi, by_title, by_pii


_CROSSREF_CACHE: dict[str, dict[str, str]] = {}


def crossref_jvc_metadata(title: str) -> dict[str, str]:
    """제목을 이용해 JVC DOI와 최신 권·호·페이지 정보를 보강합니다."""
    normalized = normalize_title(title)
    if not normalized:
        return {}
    if normalized in _CROSSREF_CACHE:
        return _CROSSREF_CACHE[normalized]

    params = {
        "query.title": title,
        "filter": "issn:1760-2734",
        "rows": "3",
        "select": "DOI,title,volume,issue,page,URL",
    }
    if NCBI_EMAIL:
        params["mailto"] = NCBI_EMAIL

    try:
        response = SESSION.get(
            CROSSREF_WORKS_URL,
            params=params,
            timeout=45,
        )
        response.raise_for_status()
        items = response.json().get("message", {}).get("items", [])
    except (requests.RequestException, ValueError) as error:
        print(
            f"경고: Crossref DOI 확인 실패 ({title[:60]}): {error}",
            file=sys.stderr,
        )
        _CROSSREF_CACHE[normalized] = {}
        return {}

    best_item: dict = {}
    best_score = 0.0

    for item in items:
        candidate_titles = item.get("title") or []
        if not candidate_titles:
            continue
        candidate = normalize_title(str(candidate_titles[0]))
        score = SequenceMatcher(None, normalized, candidate).ratio()
        if score > best_score:
            best_item = item
            best_score = score

    if best_score < 0.88:
        result: dict[str, str] = {}
    else:
        result = {
            "doi": normalize_doi(str(best_item.get("DOI", ""))),
            "volume": clean(str(best_item.get("volume", ""))),
            "issue": clean(str(best_item.get("issue", ""))),
            "pages": clean(str(best_item.get("page", ""))),
            "article_url": clean(str(best_item.get("URL", ""))),
        }

    _CROSSREF_CACHE[normalized] = result
    time.sleep(0.1)
    return result


def parse_jvc_source(value: str) -> dict[str, str]:
    result = {"volume": "", "issue": "", "pages": ""}
    patterns = {
        "volume": r"\bVolume\s+([^,;]+)",
        "issue": r"\bIssue\s+([^,;]+)",
        "pages": r"\bPages?\s+([^,;]+)",
    }

    for field, pattern in patterns.items():
        match = re.search(pattern, value, re.I)
        if match:
            result[field] = clean(match.group(1))

    return result


def paper_richness(paper: dict) -> int:
    return sum((
        100 if paper.get("pmid") else 0,
        30 if paper.get("abstract") else 0,
        20 if has_formal_bibliography(paper) else 0,
        10 if paper.get("doi") else 0,
    ))


def merge_paper_records(first: dict, second: dict) -> dict:
    primary, secondary = (
        (first, second)
        if paper_richness(first) >= paper_richness(second)
        else (second, first)
    )
    merged = dict(primary)

    for field, value in secondary.items():
        if field in {"topics", "matched_authors", "affiliations", "universities"}:
            combined = list(merged.get(field) or [])
            for item in value or []:
                if item not in combined:
                    combined.append(item)
            merged[field] = combined
        elif field == "first_collected_at":
            dates = [
                parsed for raw in (merged.get(field, ""), value)
                if (parsed := parse_iso_datetime(str(raw or "")))
            ]
            if dates:
                merged[field] = min(dates).isoformat()
        elif field in {
            "selected_journal", "article_in_press", "publisher_formal",
            "ever_article_in_press", "formally_published",
        }:
            merged[field] = bool(merged.get(field) or value)
        elif not merged.get(field) and value not in (None, "", [], {}):
            merged[field] = value

    if primary.get("source_type") == "pubmed":
        merged["source_type"] = "pubmed"
    return merged


def deduplicate_papers(papers: list[dict]) -> list[dict]:
    unique: dict[str, dict] = {}

    for paper in papers:
        doi = normalize_doi(str(paper.get("doi", "")))
        if doi:
            paper["doi"] = doi
        pii = clean(str(paper.get("pii", ""))).upper()
        pii = pii or extract_pii(str(paper.get("article_url", "")))
        if pii:
            paper["pii"] = pii

        key = (
            f"doi:{doi}" if doi
            else f"pmid:{paper.get('pmid')}" if paper.get("pmid")
            else f"pii:{pii}" if pii
            else f"title:{normalize_title(str(paper.get('title', '')))}"
        )
        if key in unique:
            unique[key] = merge_paper_records(unique[key], paper)
        else:
            unique[key] = paper

    return list(unique.values())


def carry_forward_unresolved_preproofs(
    papers: list[dict],
    previous_papers: list[dict],
) -> int:
    by_doi, by_title, by_pii = paper_indexes(papers)
    carried = 0

    for previous in previous_papers:
        was_preproof = bool(
            previous.get("article_in_press")
            or previous.get("ever_article_in_press")
        )
        if not was_preproof or previous.get("formally_published"):
            continue

        doi = normalize_doi(str(previous.get("doi", "")))
        title = normalize_title(str(previous.get("title", "")))
        pii = clean(str(previous.get("pii", ""))).upper()
        pii = pii or extract_pii(str(previous.get("article_url", "")))

        if (
            (doi and doi in by_doi)
            or (pii and pii in by_pii)
            or (title and title in by_title)
        ):
            continue

        papers.append(dict(previous))
        carried += 1

    return carried


def parse_iso_datetime(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.combine(
                date.fromisoformat(value[:10]),
                datetime.min.time(),
                tzinfo=timezone.utc,
            )
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def collection_identity_keys(paper: dict) -> list[tuple[str, str]]:
    """Stable identifiers survive RSS-to-PubMed and bibliography updates."""
    values = {
        "doi": normalize_doi(str(paper.get("doi") or "")),
        "pmid": clean(str(paper.get("pmid") or "")),
        "pii": clean(str(paper.get("pii") or "")).upper()
        or extract_pii(str(paper.get("article_url") or "")),
        "external_id": clean(str(paper.get("external_id") or "")),
    }
    return [(kind, value) for kind, value in values.items() if value]


def apply_collection_dates(
    papers: list[dict],
    previous_papers: list[dict],
    run_time: datetime,
) -> int:
    """Keep first collection dates; only genuinely new records use this run."""
    by_identity: dict[tuple[str, str], list[dict]] = {}
    by_title: dict[str, list[dict]] = {}
    for previous in previous_papers:
        for key in collection_identity_keys(previous):
            by_identity.setdefault(key, []).append(previous)
        title = normalize_title(str(previous.get("title") or ""))
        if title:
            by_title.setdefault(title, []).append(previous)

    newly_collected = 0
    for paper in papers:
        matches = []
        for key in collection_identity_keys(paper):
            matches.extend(by_identity.get(key, []))

        if not matches:
            title = normalize_title(str(paper.get("title") or ""))
            current_ids = dict(collection_identity_keys(paper))
            for previous in by_title.get(title, []):
                previous_ids = dict(collection_identity_keys(previous))
                if any(
                    current_ids.get(kind) and previous_ids.get(kind)
                    and current_ids[kind] != previous_ids[kind]
                    for kind in ("doi", "pmid", "pii")
                ):
                    continue
                matches.append(previous)

        dates = [
            parsed for record in [paper, *matches]
            if (parsed := parse_iso_datetime(str(
                record.get("first_collected_at") or ""
            )))
        ]
        if not dates and matches:
            # Legacy pre-proof dates are evidence of an earlier collection.
            dates = [
                parsed for record in matches
                if (parsed := parse_iso_datetime(str(
                    record.get("first_seen_as_preproof_at") or ""
                )))
            ]
        if not matches and not dates:
            newly_collected += 1
        paper["first_collected_at"] = (
            min(dates) if dates else run_time
        ).astimezone(timezone.utc).isoformat()

    return newly_collected


def collection_sort_key(paper: dict) -> tuple:
    collected = parse_iso_datetime(str(paper.get("first_collected_at") or ""))
    return (
        collected.timestamp() if collected else 0,
        paper.get("sort_date") or "",
        int(paper.get("pmid") or 0),
        paper.get("title") or "",
    )


def apply_publication_transitions(
    papers: list[dict],
    previous_papers: list[dict],
    run_time: datetime,
) -> int:
    previous_by_doi, previous_by_title, previous_by_pii = paper_indexes(
        previous_papers
    )
    transitions = 0

    for paper in papers:
        doi = normalize_doi(str(paper.get("doi", "")))
        title = normalize_title(str(paper.get("title", "")))
        pii = clean(str(paper.get("pii", ""))).upper()
        pii = pii or extract_pii(str(paper.get("article_url", "")))

        previous = previous_by_doi.get(doi) if doi else None
        if previous is None and pii:
            previous = previous_by_pii.get(pii)
        if previous is None and title:
            candidate = previous_by_title.get(title)
            candidate_doi = normalize_doi(str(
                (candidate or {}).get("doi", "")
            ))
            if candidate is not None and (
                not doi or not candidate_doi or doi == candidate_doi
            ):
                previous = candidate

        if doi:
            paper["doi"] = doi
            paper["tracking_key"] = f"doi:{doi}"
        elif pii:
            paper["tracking_key"] = f"pii:{pii}"

        if previous:
            for field in (
                "first_seen_as_preproof_at", "early_online_date",
                "formal_publication_detected_at",
                "formal_publication_highlight_until",
            ):
                if previous.get(field) and not paper.get(field):
                    paper[field] = previous[field]
            for field in ("volume", "issue", "pages"):
                if previous.get(field) and not paper.get(field):
                    paper[field] = previous[field]
            if previous.get("publisher_formal"):
                paper["publisher_formal"] = True

        was_preproof = bool(previous and (
            previous.get("article_in_press")
            or previous.get("ever_article_in_press")
        ))
        is_preproof = bool(paper.get("article_in_press"))
        is_formal = has_formal_bibliography(paper)

        if is_preproof:
            paper["ever_article_in_press"] = True
            paper["first_seen_as_preproof_at"] = (
                paper.get("first_seen_as_preproof_at")
                or run_time.date().isoformat()
            )
            paper["early_online_date"] = (
                paper.get("early_online_date")
                or paper.get("sort_date")
                or run_time.date().isoformat()
            )

        previously_transitioned = bool(
            previous and previous.get("formally_published")
        )
        if is_formal and (was_preproof or previously_transitioned):
            newly_transitioned = not previously_transitioned
            detected = parse_iso_datetime(str(
                paper.get("formal_publication_detected_at", "")
            )) or run_time
            highlight_until = detected + timedelta(
                days=FORMAL_PUBLICATION_HIGHLIGHT_DAYS
            )

            paper["article_in_press"] = False
            paper["ever_article_in_press"] = True
            paper["formally_published"] = True
            paper["publication_status"] = "formally_published"
            paper["publication_transition"] = (
                "article_in_press_to_formal"
            )
            paper["formal_publication_detected_at"] = detected.isoformat()
            paper["formal_publication_highlight_until"] = (
                highlight_until.isoformat()
            )
            paper["recently_formally_published"] = (
                run_time <= highlight_until
            )
            if newly_transitioned:
                transitions += 1
        elif is_preproof:
            paper["publication_status"] = "article_in_press"
            paper["formally_published"] = False
            paper["recently_formally_published"] = False
        else:
            paper["publication_status"] = "published"
            paper["recently_formally_published"] = False

    return transitions


def rss_date(value: str) -> tuple[str, str]:
    value = clean(value)

    if not value:
        today = datetime.now(timezone.utc).date()
        iso = today.isoformat()
        return iso, iso

    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        iso = parsed.date().isoformat()
        return iso, iso
    except (TypeError, ValueError, OverflowError):
        pass

    for date_format in (
        "%d %B %Y", "%d %b %Y", "%B %Y", "%b %Y"
    ):
        try:
            parsed = datetime.strptime(value, date_format)
            iso = parsed.date().isoformat()
            return iso, iso
        except ValueError:
            pass

    match = re.search(r"\d{4}-\d{2}-\d{2}", value)
    if match:
        return match.group(0), match.group(0)

    match = re.search(r"\b(20\d{2})\b", value)
    if match:
        return f"{match.group(1)}-01-01", match.group(1)

    today = datetime.now(timezone.utc).date()
    iso = today.isoformat()
    return iso, iso


def classify_rss_species(text: str) -> str:
    species = classify_species(text, [])

    if species != "Unclear":
        return species

    lowered = text.lower()
    if re.search(
        r"\b(small animal|small animals|companion animal|companion animals)\b",
        lowered,
    ):
        return "Both"

    return "Unclear"


def rss_description_field(value: str, label: str) -> str:
    """ScienceDirect RSS description의 라벨 값을 추출합니다."""
    plain_text = strip_markup(value)
    labels = r"Publication date|Source|Author\(s\)"
    match = re.search(
        rf"(?:^|\s){re.escape(label)}:\s*(.*?)"
        rf"(?=\s+(?:{labels}):|$)",
        plain_text,
        re.I,
    )
    return clean(match.group(1)) if match else ""


def fetch_jvc_feed(
    existing_papers: list[dict],
    previous_papers: list[dict],
) -> tuple[list[dict], int, int]:
    """JVC RSS의 pre-proof와 권 배정 논문을 한 DOI 항목으로 병합합니다."""
    response = SESSION.get(JVC_RSS_URL, timeout=60)
    response.raise_for_status()
    root = ET.fromstring(response.content)

    existing_by_doi, existing_by_title, existing_by_pii = paper_indexes(
        existing_papers
    )
    previous_by_doi, previous_by_title, previous_by_pii = paper_indexes(
        previous_papers
    )

    additions: list[dict] = []
    marked_existing = 0
    formal_updates = 0

    for item in root.iter():
        if local_name(item.tag) not in {"item", "entry"}:
            continue

        title = strip_markup(rss_value(item, "title"))
        link = rss_value(item, "link", "guid", "identifier")
        description_raw = rss_value(
            item,
            "description",
            "summary",
            "content",
        )
        description = strip_markup(description_raw)
        authors = (
            strip_markup(rss_value(item, "creator", "author"))
            or rss_description_field(description_raw, "Author(s)")
        )
        date_raw = rss_value(
            item,
            "pubdate",
            "date",
            "published",
            "updated",
        )

        if not title:
            continue

        publication_date = rss_description_field(
            description_raw,
            "Publication date",
        )
        source_text = rss_description_field(description_raw, "Source")
        bibliography = parse_jvc_source(source_text)
        is_early_online = bool(re.match(
            r"^Available online\b", publication_date, re.I
        ))
        is_formal_rss = bool(
            not is_early_online and bibliography.get("volume")
        )
        if not is_early_online and not is_formal_rss:
            continue

        date_display_source = publication_date
        if is_early_online:
            date_display_source = re.sub(
                r"^Available online\s*",
                "",
                publication_date,
                flags=re.I,
            )
        date_raw = date_raw or date_display_source

        combined = " ".join([
            title,
            description,
            authors,
        ])
        doi = doi_from_text(" ".join([
            link,
            description_raw,
            rss_value(item, "identifier"),
        ]))
        normalized_title = normalize_title(title)
        pii = extract_pii(" ".join([
            link,
            rss_value(item, "guid", "identifier"),
        ]))

        known = (
            existing_by_doi.get(doi) if doi else None
        ) or (
            existing_by_pii.get(pii) if pii else None
        ) or existing_by_title.get(normalized_title)
        previous = (
            previous_by_doi.get(doi) if doi else None
        ) or (
            previous_by_pii.get(pii) if pii else None
        ) or previous_by_title.get(normalized_title)

        if not doi:
            doi = normalize_doi(str(
                (known or previous or {}).get("doi", "")
            ))

        crossref: dict[str, str] = {}
        if not doi or (
            is_formal_rss
            and not bibliography.get("issue")
            and not bibliography.get("pages")
        ):
            crossref = crossref_jvc_metadata(title)
            doi = doi or crossref.get("doi", "")
            for field in ("volume", "issue", "pages"):
                bibliography[field] = (
                    bibliography.get(field) or crossref.get(field, "")
                )

        existing = (
            existing_by_doi.get(doi) if doi else None
        ) or (
            existing_by_pii.get(pii) if pii else None
        ) or existing_by_title.get(normalized_title)

        if existing is not None:
            if doi and not existing.get("doi"):
                existing["doi"] = doi
            if pii:
                existing["pii"] = pii
            if not existing.get("article_url"):
                existing["article_url"] = (
                    crossref.get("article_url") or link
                )

            if is_early_online and not has_formal_bibliography(existing):
                existing["article_in_press"] = True
                existing["early_online_date"] = (
                    existing.get("early_online_date")
                    or rss_date(date_raw)[0]
                )
                marked_existing += 1
            elif is_formal_rss:
                existing["publisher_formal"] = True
                existing["article_in_press"] = False
                for field in ("volume", "issue", "pages"):
                    if bibliography.get(field):
                        existing[field] = bibliography[field]
                formal_updates += 1
            continue

        species = classify_rss_species(combined)

        # VetCardio Papers는 개/고양이 논문만 표시합니다.
        if species == "Unclear":
            continue

        sort_date, date_display = rss_date(date_raw)
        stable_source = doi or pii or link or title
        stable_id = hashlib.sha1(
            stable_source.encode("utf-8")
        ).hexdigest()[:16]

        article_url = (
            crossref.get("article_url") or f"https://doi.org/{doi}"
            if doi
            else link
        )

        classification_text = " ".join([
            title,
            description,
            "Journal of Veterinary Cardiology",
        ])

        addition = {
            "pmid": "",
            "external_id": f"jvc-{stable_id}",
            "title": title,
            "authors_text": authors,
            "affiliations": [],
            "universities": [],
            "journal": "Journal of Veterinary Cardiology",
            "publication_date": (
                f"Article in Press · {date_display}"
                if is_early_online else publication_date
            ),
            "sort_date": sort_date,
            "volume": bibliography.get("volume", ""),
            "issue": bibliography.get("issue", ""),
            "pages": bibliography.get("pages", ""),
            # RSS에는 초록이 없는 경우가 많아 설명 필드를 초록으로
            # 오인하지 않고 비워 둡니다.
            "abstract": "",
            "doi": doi,
            "pii": pii,
            "pmcid": "",
            "pubmed_url": "",
            "article_url": article_url,
            "species": species,
            "topics": classify_topics(classification_text),
            "selected_journal": True,
            "matched_authors": [],
            "article_in_press": is_early_online,
            "publisher_formal": is_formal_rss,
            "early_online_date": sort_date if is_early_online else "",
            "source_type": "sciencedirect_rss",
        }
        additions.append(addition)
        if doi:
            existing_by_doi[doi] = addition
        if pii:
            existing_by_pii[pii] = addition
        existing_by_title[normalized_title] = addition

    return additions, marked_existing, formal_updates



FRONTIERS_CROSSREF_ISSN = "2297-1769"
FRONTIERS_CROSSREF_LOOKBACK_DAYS = 30
FRONTIERS_CROSSREF_SOURCE = "frontiers_crossref"


def parse_frontiers_crossref(item: dict) -> dict | None:
    doi = normalize_doi(str(item.get("DOI") or ""))
    titles = item.get("title") or []
    title = strip_markup(str(titles[0])) if titles else ""
    if not doi.startswith("10.3389/fvets.") or not title:
        return None
    abstract = strip_markup(str(item.get("abstract") or ""))
    rows, names, affiliations = [], [], []
    for author in item.get("author") or []:
        last = clean(str(author.get("family") or ""))
        fore = clean(str(author.get("given") or ""))
        initials = "".join(part[0] for part in re.findall(r"[^\W\d_]+", fore))
        if last:
            rows.append({"last": last, "fore": fore, "initials": initials})
        name = clean(f"{fore} {last}") or clean(str(author.get("name") or ""))
        if name:
            names.append(name)
        for affiliation in author.get("affiliation") or []:
            value = clean(str(affiliation.get("name") or ""))
            if value and value not in affiliations:
                affiliations.append(value)
    tracked = matched_authors(rows)
    species = classify_species(f"{title} {abstract}", [])
    relevant = is_relevant(title, abstract, [])
    if species == "Unclear" or not (relevant or tracked):
        return None
    published = None
    for field in ("published-online", "published", "published-print", "issued"):
        parts = (item.get(field) or {}).get("date-parts") or []
        if parts and len(parts[0]) >= 3:
            try:
                published = date(*parts[0][:3])
                break
            except (ValueError, TypeError):
                continue
    if published is None:
        return None
    return {
        "pmid": "",
        "external_id": "frontiers-" + hashlib.sha1(doi.encode("utf-8")).hexdigest()[:16],
        "title": title,
        "authors_text": ", ".join(names),
        "affiliations": affiliations,
        "universities": match_universities(affiliations),
        "journal": "Frontiers in Veterinary Science",
        "publication_date": published.isoformat(),
        "sort_date": published.isoformat(),
        "volume": str(item.get("volume") or ""),
        "issue": str(item.get("issue") or ""),
        "pages": str(item.get("page") or item.get("article-number") or ""),
        "abstract": abstract,
        "doi": doi,
        "pmcid": "",
        "pubmed_url": "",
        "article_url": f"https://doi.org/{doi}",
        "species": species,
        "topics": classify_topics(f"{title} {abstract}"),
        "selected_journal": relevant,
        "matched_authors": tracked,
        "article_in_press": False,
        "publisher_formal": True,
        "source_type": FRONTIERS_CROSSREF_SOURCE,
    }


def fetch_frontiers_crossref(run_time: datetime) -> list[dict]:
    today = run_time.date()
    start = today - timedelta(days=FRONTIERS_CROSSREF_LOOKBACK_DAYS)
    params = {
        "filter": (
            f"issn:{FRONTIERS_CROSSREF_ISSN},type:journal-article,"
            f"from-pub-date:{start.isoformat()},until-pub-date:{today.isoformat()}"
        ),
        "rows": 200,
        "cursor": "*",
    }
    if NCBI_EMAIL:
        params["mailto"] = NCBI_EMAIL
    records, seen = [], set()
    while True:
        response = SESSION.get(CROSSREF_WORKS_URL, params=params, timeout=60)
        response.raise_for_status()
        message = response.json()["message"]
        items = message["items"]
        for item in items:
            paper = parse_frontiers_crossref(item)
            if paper is None or paper["doi"] in seen:
                continue
            if not start.isoformat() <= paper["sort_date"] <= today.isoformat():
                continue
            seen.add(paper["doi"])
            records.append(paper)
        cursor = message.get("next-cursor")
        if len(items) < params["rows"] or not cursor:
            break
        params["cursor"] = cursor
        time.sleep(0.1)
    return records


def merge_frontiers_crossref(
    papers: list[dict], previous_papers: list[dict], records: list[dict],
) -> tuple[int, int]:
    fresh = {paper["doi"]: paper for paper in records}
    carried = 0
    for previous in previous_papers:
        if previous.get("source_type") != FRONTIERS_CROSSREF_SOURCE:
            continue
        doi = normalize_doi(str(previous.get("doi") or ""))
        if not doi:
            continue
        if doi in fresh:
            fresh[doi] = merge_paper_records(fresh[doi], previous)
        else:
            fresh[doi] = dict(previous)
            carried += 1
    by_title = {}
    for doi, paper in fresh.items():
        title = normalize_title(str(paper.get("title") or ""))
        if title:
            by_title.setdefault(title, []).append(doi)
    for paper in papers:
        if not paper.get("pmid") or paper.get("doi"):
            continue
        if str(paper.get("journal") or "").casefold() not in {
            "frontiers in veterinary science", "front vet sci"
        }:
            continue
        matches = by_title.get(normalize_title(str(paper.get("title") or "")), [])
        if len(matches) == 1:
            paper["doi"] = matches[0]
    existing_dois = {
        normalize_doi(str(paper.get("doi") or "")) for paper in papers
    }
    added = sum(doi not in existing_dois for doi in fresh)
    papers.extend(fresh.values())
    return added, carried


def main() -> None:
    run_time = datetime.now(timezone.utc)
    previous_papers = load_previous_papers()
    print(f"이전 상태: {len(previous_papers):,}개 논문 불러옴")

    journal_terms = " OR ".join(
        f'"{journal}"[Journal]'
        for journal in TRACKED_JOURNALS.values()
    )
    author_terms = " OR ".join(
        f'"{last} {initials}"[Author]'
        for aliases in TRACKED_AUTHORS.values()
        for last, initials in aliases
    )

    journal_query = (
        f"({journal_terms}) AND {SPECIES_QUERY} "
        f"AND {CARDIO_QUERY} {NOT_HUMAN_ONLY}"
    )
    # 추적 연구자는 심장 분야로 제한하지 않고,
    # 개·고양이가 포함된 모든 PubMed 논문을 수집합니다.
    author_query = (
        f"({author_terms}) AND {SPECIES_QUERY} "
        f"{NOT_HUMAN_ONLY}"
    )

    print("1/4 지정 저널 후보 검색")
    journal_pmids = set(esearch(journal_query))

    print("2/4 추적 연구자 후보 검색")
    author_pmids = set(esearch(author_query))

    all_pmids = sorted(
        journal_pmids | author_pmids,
        key=int,
        reverse=True,
    )

    if not all_pmids:
        raise RuntimeError(
            "검색 결과가 0개라서 기존 papers.json을 변경하지 않습니다."
        )

    print(
        f"3/4 후보 {len(all_pmids):,}개에서 "
        "지정 저널의 비심장 논문을 제거하고 추적 연구자 논문은 유지합니다."
    )

    papers: list[dict] = []

    for node in efetch(all_pmids):
        parsed = parse_article(node, journal_pmids, author_pmids)
        if parsed is not None:
            papers.append(parsed)

    try:
        jvc_records, jvc_marked_existing, jvc_formal_updates = (
            fetch_jvc_feed(papers, previous_papers)
        )
        papers.extend(jvc_records)
        print(
            "JVC RSS: "
            f"신규 {len(jvc_records):,}개, "
            f"Article in Press 병합 {jvc_marked_existing:,}개, "
            f"정식 서지정보 병합 {jvc_formal_updates:,}개"
        )
    except Exception as error:
        # ScienceDirect RSS 문제로 PubMed 전체 업데이트가 멈추지 않게 합니다.
        print(
            "경고: JVC Article in Press RSS 수집 실패: "
            f"{error}",
            file=sys.stderr,
        )

    frontiers_records = []
    try:
        frontiers_records = fetch_frontiers_crossref(run_time)
    except Exception as error:
        print(
            f"경고: Frontiers Crossref 수집 실패: {error}",
            file=sys.stderr,
        )
    frontiers_added, frontiers_carried = merge_frontiers_crossref(
        papers, previous_papers, frontiers_records,
    )
    print(
        f"Frontiers Crossref: 조회 {len(frontiers_records):,}개, "
        f"PubMed 미수집 {frontiers_added:,}개, 기존 유지 {frontiers_carried:,}개"
    )

    carried = carry_forward_unresolved_preproofs(papers, previous_papers)
    papers = deduplicate_papers(papers)
    transitions = apply_publication_transitions(
        papers,
        previous_papers,
        run_time,
    )
    print(
        "JVC DOI 추적: "
        f"RSS에서 사라진 pre-proof {carried:,}개 유지, "
        f"정식 출판 전환 {transitions:,}개 감지"
    )

    newly_collected = apply_collection_dates(papers, previous_papers, run_time)
    print(f"최초 수집일 추적: 신규 {newly_collected:,}개")
    papers.sort(key=collection_sort_key, reverse=True)
    enrich_citations(papers, previous_papers, run_time)

    data = {
        "generated_at": run_time.isoformat(),
        "total": len(papers),
        "collection_tracking_version": COLLECTION_TRACKING_VERSION,
        "filter_version": "major-journal-filter-jvc-frontiers-crossref-2026-12-15",
        "jvc_publication_tracking_version": JVC_PUBLICATION_TRACKING_VERSION,
        "formal_publication_highlight_days": (
            FORMAL_PUBLICATION_HIGHLIGHT_DAYS
        ),
        "tracked_journals": list(TRACKED_JOURNALS.keys()),
        "tracked_authors": list(TRACKED_AUTHORS.keys()),
        "university_filter_version": UNIVERSITY_FILTER_VERSION,
        "universities": university_catalog(papers),
        "citation_source": "OpenAlex",
        "papers": papers,
    }

    temporary = OUTPUT.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(OUTPUT)

    print(f"4/4 완료: 관련 논문 {len(papers):,}개 저장")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"오류: {error}", file=sys.stderr)
        raise
