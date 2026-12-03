"""Generate small, searchable synthetic PDFs for local and release checks."""


def synthetic_pdf(path, lines=(), *, pages=None):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    try:
        for page_lines in pages if pages is not None else (lines,):
            page = writer.add_blank_page(width=612, height=792)
            if not page_lines:
                continue
            font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                     NameObject('/Subtype'): NameObject('/Type1'),
                                     NameObject('/BaseFont'): NameObject('/Helvetica')})
            page[NameObject('/Resources')] = DictionaryObject({
                NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
            content = DecodedStreamObject()
            escaped = [line.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)') for line in page_lines]
            content.set_data(('BT /F1 12 Tf 14 TL 40 700 Td\n' +
                              '\n'.join(f'({line}) Tj T*' for line in escaped) + '\nET').encode('ascii'))
            page[NameObject('/Contents')] = writer._add_object(content)
        writer.write(path)
    finally:
        writer.close()
