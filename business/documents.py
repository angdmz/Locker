from moneyed import Money


class Document:
    def __init__(self, title, amount, currency):
        self.price = Money(amount=amount, currency=currency)
        self.title = title

    @staticmethod
    def presented_as(title, price, currency):
        return Document(title, price, currency)

    def is_priced(self, price):
        return price == self.price.amount

    def is_titled(self, title):
        return title == self.title

    def __str__(self):
        return f"{self.title}"


class PublishedDocument(Document):
    def __init__(self, title, price, currency, publication_date):
        super().__init__(title, price, currency)
        self.publication_date = publication_date

    @staticmethod
    def presented_as(title, price, currency, publication_date):
        return PublishedDocument(title, price, currency, publication_date)

    @staticmethod
    def published_from(document, publication_date):
        p = PublishedDocument.presented_as(document.title, document.price.amount, document.price.currency,
                                           publication_date)
        return p

    def is_published_on_date(self, date_to_check):
        return (date_to_check.year, date_to_check.month, date_to_check.day, ) == (self.publication_date.year, self.publication_date.month, self.publication_date.day)

