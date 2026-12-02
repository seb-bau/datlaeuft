from pypdf.generic import BooleanObject, NameObject


DUPLEX_SEPARATOR = "/DatlaeuftDuplexSeparator"


def add_duplex_separator(writer, index=None):
    index = len(writer.pages) if index is None else index
    if index < 1 or index % 2 == 0:
        return False
    previous = writer.pages[index - 1]
    writer.insert_blank_page(
        width=previous.mediabox.width, height=previous.mediabox.height, index=index,
    )
    writer.pages[index][NameObject(DUPLEX_SEPARATOR)] = BooleanObject(True)
    return True
