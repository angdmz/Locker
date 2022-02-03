from unittest import TestCase

# Create your tests here.
from datetime import datetime

from business.documents import Document, PublishedDocument
from business.exceptions import DocumentNotPresented
from business.users import User


class TestUser(TestCase):
    USER_NAME = "Jesy Fux"
    SECOND_USER_NAME = "Super turka"
    USER_DOCUMENT_TITLE = "Pack 1"
    USER_DOCUMENT_PRICE = 10
    USER_DOCUMENT_CURRENCY = 'USD'
    USER_DOCUMENT_PUBLICATION_DATE = datetime.strptime('2020-10-10',
                                                       "%Y-%m-%d")
    SECOND_USER_DOCUMENT_TITLE = "Super pack"
    SECOND_USER_DOCUMENT_PRICE = 12
    SECOND_USER_DOCUMENT_CURRENCY = 'USD'

    def test_user_is_named(self):
        u = self.create_first_user()
        self.assertTrue(u.is_named(self.USER_NAME))
        self.assertFalse(u.is_named(self.SECOND_USER_NAME))

    def create_first_user(self):
        return User.named_as(self.USER_NAME)

    def test_user_presents_document(self):
        u = self.create_first_user()
        u.present_document(self.USER_DOCUMENT_TITLE, self.USER_DOCUMENT_PRICE,
                           self.USER_DOCUMENT_CURRENCY)
        self.assertTrue(u.has_document_titled(self.USER_DOCUMENT_TITLE))
        self.assertFalse(u.has_document_titled(self.SECOND_USER_DOCUMENT_TITLE))

    def test_user_publish_document(self):
        u = self.create_first_user()
        u.present_document(self.USER_DOCUMENT_TITLE, self.USER_DOCUMENT_PRICE, self.USER_DOCUMENT_CURRENCY)
        u.publish_document(self.USER_DOCUMENT_TITLE,
                           self.USER_DOCUMENT_PUBLICATION_DATE)
        u.has_document_published(self.USER_DOCUMENT_TITLE)
        u.has_document_published_on_date(self.USER_DOCUMENT_TITLE,
                                         self.USER_DOCUMENT_PUBLICATION_DATE)

    def test_user_cant_publish_not_presented_document(self):
        u = self.create_first_user()
        with self.assertRaises(DocumentNotPresented):
            u.publish_document(self.USER_DOCUMENT_TITLE, self.USER_DOCUMENT_PUBLICATION_DATE)


class TestDocument(TestCase):
    DOCUMENT_PRICE = 10
    DOCUMENT_CURRENCY = 'USD'
    DOCUMENT_TITLE = "Some title"
    DOCUMENT_PUBLICATION_DATE = datetime.strptime('2020-10-10', "%Y-%m-%d")

    def create_test_document(self):
        return Document.presented_as(self.DOCUMENT_TITLE, self.DOCUMENT_PRICE,
                                     self.DOCUMENT_CURRENCY)

    def create_test_published_document(self):
        return PublishedDocument.presented_as(
            self.DOCUMENT_TITLE, self.DOCUMENT_PRICE, self.DOCUMENT_CURRENCY,
            self.DOCUMENT_PUBLICATION_DATE)

    def test_document_is_priced(self):
        doc = self.create_test_document()
        self.assertTrue(doc.is_priced(self.DOCUMENT_PRICE))

    def test_document_is_published_in(self, ):
        doc = self.create_test_published_document()
        d = datetime(2020, 10, 10, 0, 0, 0)
        self.assertTrue(doc.is_published_on_date(d))

    def test_document_is_not_published_in(self, ):
        doc = self.create_test_published_document()
        d = datetime(2020, 10, 11, 0, 0, 0)
        self.assertFalse(doc.is_published_on_date(d))
