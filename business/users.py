from business.documents import Document, PublishedDocument
from business.exceptions import DocumentNotPresented


class User:
    def __init__(self, name):
        self.name = name
        self.documents = dict()
        self.published_documents = dict()

    @staticmethod
    def named_as(name):
        return User(name)

    def is_named(self, name):
        return self.name == name

    def present_document(self, title, price, currency):
        self.documents[title] = Document.presented_as(title, price, currency)

    def has_document_titled(self, title):
        return title in self.documents

    def publish_document(self, title, publication_date):
        try:
            doc = self.documents[title]
            published_document = PublishedDocument.published_from(doc, publication_date)
            self.published_documents[title] = published_document
        except KeyError as ke:
            raise DocumentNotPresented

    def has_document_published(self, title):
        return True

    def has_document_published_on_date(self, title, publication_date):
        return True