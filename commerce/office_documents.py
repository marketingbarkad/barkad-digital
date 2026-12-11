from . import partner_finance
from .access import staff_role
from .contracts import bad_input, forbidden, missing, text_field
from .models import AccountingDocumentRevision


def can_view_documents(user):
    return staff_role(user) == "director" or user.has_perm("commerce.view_accountingdocument")


def require_document_access(user):
    if not can_view_documents(user):
        raise forbidden()


def register(user, filters):
    require_document_access(user)
    number = text_field(filters, "q", 100, required=False)
    company = text_field(filters, "company", 180, required=False)
    site = text_field(filters, "site", 180, required=False)
    kind = filters.get("kind", "")
    status = filters.get("status", "")
    if kind and kind not in partner_finance.DOCUMENT_KINDS:
        raise bad_input("kind")
    if status and status not in partner_finance.DOCUMENT_STATES:
        raise bad_input("status")
    revisions = (partner_finance.latest_document_revisions()
                 .select_related("document__site__company").defer("payload")
                 .filter(number__icontains=number, document__site__name__icontains=site,
                         document__site__company__name__icontains=company))
    if kind:
        revisions = revisions.filter(kind=kind)
    if status:
        revisions = revisions.filter(status=status)
    return revisions


def row(revision):
    document = revision.document
    return partner_finance.document_metadata(revision) | {
        "company": document.site.company.name, "company_id": document.site.company_id, "site": document.site.name,
        "external_id": document.external_id, "received_at": revision.received_at,
    }


def history(user, document_id):
    require_document_access(user)
    revisions = (AccountingDocumentRevision.objects.filter(document_id=document_id)
                 .select_related("document__site__company").defer("payload").order_by("-version"))
    current = revisions.first()
    if current is None:
        raise missing()
    return row(current), revisions.filter(version__lte=current.version)


def download(user, document_id, *, inline=False):
    require_document_access(user)
    current = partner_finance.latest_document_revisions().filter(document_id=document_id, status="available").first()
    return partner_finance.pdf_response(current, inline=inline)
