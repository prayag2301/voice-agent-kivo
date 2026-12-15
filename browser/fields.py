"""Selectors verified on the public EspoCRM demo."""

DEMO_URL = "https://demo.us.espocrm.com/?l=en_GB"
LEADS = 'a.nav-link[href="#Lead"]'
CREATE = 'a[data-action="create"][href="#Lead/create"]'
SAVE = 'button[data-action="save"]:visible'
CANCEL = 'button[data-action="cancel"]:visible'
ENUM_FIELDS = {"source", "status"}
STATUS_GROUP = '.field[data-name="status"]'
SOURCE_GROUP = '.field[data-name="source"]'

FIELDS = {
    "first_name": 'input[data-name="firstName"]',
    "last_name": 'input[data-name="lastName"]',
    "company": 'input[data-name="accountName"]',
    "email": 'input.email-address',
    "phone": 'input.phone-number',
    "source": 'select[data-name="source"]',
    "status": 'select[data-name="status"]',
}
