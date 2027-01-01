"""
RAG: answers from the store's own documents.
  extract.py  PDF / DOCX / MD / TXT -> text with "# headings"
  index.py    text -> sections -> database (only changed sections are embedded again)
  search.py   role filter + word search + meaning search
  answer.py   checked answer with its source, or "I don't have that information"
"""
