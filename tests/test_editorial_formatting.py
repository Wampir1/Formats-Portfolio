import copy
import json
import uuid
from dataclasses import asdict, replace

import pytest

from formats.editorial_template import email_prefix
from formats.formatting import (EMAIL_VARIANTS, EDITORIAL_TEMPLATE_KEY, bold_spans,
                                rich_text, style_segments)
from formats.google_export import (Delivery, document_profile, fill_requests, marker, paragraphs, paragraph_text,
    final_ranges, russian_style_requests, template_locations, utf16, verify_export, verify_russian_styles)
from formats.store import Store
from formats.text_validation import validate_texts
from formats.writer import MODELS, ensure_languages
from test_russian_press import RussianFakeAPI, apply_batch, russian_template_doc
from test_writer import claimed, response, writer_with
from text_samples import sample_texts, sized_text


def editorial_template_doc():
    doc=russian_template_doc();loc=template_locations(doc)
    tab,start,_=loc['RU','email_header'];end=loc['RU','email_body'][1]
    return apply_batch(doc,[{'deleteContentRange':{'range':{'tabId':tab,'startIndex':start,'endIndex':end}}},
                           {'insertText':{'location':{'tabId':tab,'index':start},'text':email_prefix()}}])


class EditorialFakeAPI(RussianFakeAPI):
    def __init__(self,texts):
        super().__init__(texts);self.docs['template']=editorial_template_doc()


@pytest.mark.parametrize('field',[f for pair in EMAIL_VARIANTS for f in pair])
@pytest.mark.parametrize('length',[69,70,71])
def test_each_email_variant_has_its_own_seventy_character_limit(field,length):
    texts=replace(sample_texts('RU'),**{field:sized_text(length)})
    issues=validate_texts('RU',texts)
    assert ([i.field for i in issues]==[field]) if length==71 else not issues


def test_short_dash_conversion_precedes_acceptance_and_emphasis_keeps_plain_lengths(tmp_path):
    store,job=claimed(tmp_path);calls=[]
    source=replace(sample_texts('RU'),email_body='Уважаемый #NAME!\nМосква — 12 ноября.\nС уважением, команда DemoLabs',
                   emphasis={'email_body':['Москва — 12 ноября']})
    saved=ensure_languages(store,job,lambda:writer_with([response(texts=source)],calls))['RU']
    assert saved.email_body==source.email_body.replace('—','–')
    assert saved.emphasis=={'email_body':['Москва – 12 ноября']}
    assert not validate_texts('RU',saved) and len(calls)==1
    assert store.accepted_texts(job['id'])['RU']==saved


def test_utf16_bold_ranges_keep_italic_quote_and_escape_html_without_changing_text():
    template=editorial_template_doc()
    texts=replace(sample_texts('RU'),press_quote='«👩‍💻 Москва, 12 ноября и Москва <script>», – представитель DemoLabs.',
                  emphasis={'press_quote':['Москва','12 ноября','Москва, 12 ноября','not present'],
                            'telegram':['LegacyLabs']})
    assert bold_spans(texts,'press_quote')==[(5,22),(25,31)]
    filled=apply_batch(template,fill_requests(template,{'RU':texts}))
    styled=apply_batch(filled,russian_style_requests(template,filled,{'RU':texts}))
    assert verify_export(template,styled,{'RU':texts})['exact_text']
    checked=verify_russian_styles(template,styled,{'RU':texts})
    assert checked['email_pairs']==3 and checked['emphasis_exact'] and checked['press_quote_italic']
    rendered=str(rich_text(texts,'press_quote'))
    assert '<strong>Москва, 12 ноября</strong>' in rendered and '&lt;script&gt;' in rendered
    assert '<script>' not in rendered
    assert all(italic for _,_,_,italic in style_segments(texts,'press_quote'))


def test_three_pairs_and_emphasis_survive_retry_and_database_reopen(tmp_path):
    store=Store(tmp_path/'db.sqlite3');store.initialize();job,_=store.create_job(str(uuid.uuid4()),'Новость')
    assert job['content_version']==3
    claim=store.claim();texts=replace(sample_texts('RU'),emphasis={'email_body':['LegacyLabs']})
    assert store.save_accepted_texts(job['id'],claim['claim_token'],'RU',texts)
    assert store.finish_texts(job['id'],claim['claim_token'])
    api=EditorialFakeAPI({'RU':texts});result=Delivery(store,api).export(job['id'],'template','folder')
    reopened=Store(store.path);reopened.initialize()
    assert reopened.accepted_texts(job['id'])['RU']==texts
    batches=api.batches
    assert Delivery(reopened,api).export(job['id'],'template','folder')==result
    assert api.copies==1 and api.batches==batches and result['email_pairs']==3


def test_google_newline_style_extension_is_allowed_but_visible_letter_mismatch_is_not():
    template=editorial_template_doc()
    texts=replace(sample_texts('RU'),email_body='Уважаемый #NAME!\nМосква\nС уважением, команда DemoLabs',
                  emphasis={'email_body':['Москва']})
    filled=apply_batch(template,fill_requests(template,{'RU':texts}))
    styled=apply_batch(filled,russian_style_requests(template,filled,{'RU':texts}))
    p=next(p for p in paragraphs(styled['tabs'][0]) if paragraph_text(p)=='Москва\n')
    assert p['elements'][-1]['textRun']['content']=='\n'
    p['elements'][-1]['textRun']['textStyle']['bold']=True
    assert verify_russian_styles(template,styled,{'RU':texts})['emphasis_exact']
    p['elements'][0]['textRun']['textStyle']['bold']=False
    with pytest.raises(ValueError):verify_russian_styles(template,styled,{'RU':texts})


def test_all_six_subject_lines_ignore_saved_emphasis_and_existing_bold_is_removed():
    template=editorial_template_doc();sample=sample_texts('RU')
    fields=[f for pair in EMAIL_VARIANTS for f in pair]
    texts=replace(sample,emphasis={f:[getattr(sample,f)] for f in fields} |
                  {'email_body':['LegacyLabs'],'press_quote':['представителя']})
    for f in fields:
        assert not bold_spans(texts,f) and '<strong>' not in str(rich_text(texts,f))
    assert '<strong>LegacyLabs</strong>' in str(rich_text(texts,'email_body'))
    assert '<em><strong>представителя</strong></em>' in str(rich_text(texts,'press_quote'))
    filled=apply_batch(template,fill_requests(template,{'RU':texts}))
    styled=apply_batch(filled,russian_style_requests(template,filled,{'RU':texts}))
    ranges=final_ranges(template,styled,{'RU':texts})
    previous=apply_batch(styled,[{'updateTextStyle':{'range':ranges['RU',f],
                                'textStyle':{'bold':True},'fields':'bold'}} for f in fields])
    with pytest.raises(ValueError):verify_russian_styles(template,previous,{'RU':texts})
    repaired=apply_batch(previous,russian_style_requests(template,previous,{'RU':texts}))
    assert verify_export(template,repaired,{'RU':texts})['exact_text']
    assert verify_russian_styles(template,repaired,{'RU':texts})['emphasis_exact']
