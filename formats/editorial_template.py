"""New template for three email pairs; all historical templates stay unchanged."""
from formats.formatting import EMAIL_VARIANTS, EDITORIAL_TEMPLATE_KEY
from formats.google_export import (DOCS, Delivery, TEMPLATE_KEY, marker,
                                  paragraphs, paragraph_text, template_locations)


def email_prefix():
    return ''.join(f'Вариант {i}\nХедер: {marker("RU", h)}\nПрехедер: {marker("RU", p)}\n\n'
                   for i, (h, p) in enumerate(EMAIL_VARIANTS, 1))


def prepare(store, api):
    with store.connection() as db:
        ids={r['key']:r['file_id'] for r in db.execute("SELECT key,file_id FROM google_files WHERE key IN ('folder:v1',?)",(TEMPLATE_KEY,))}
    folder, source = ids['folder:v1'], ids[TEMPLATE_KEY]
    api.private(folder);api.private(source)
    template_locations(api.document(source))
    file_id=Delivery(store,api).ensure_file(EDITORIAL_TEMPLATE_KEY,
        {'name':'DemoLabs Formats – три пары письма и жирные акценты','parents':[folder]},source)
    api.private(file_id);doc=api.document(file_id)
    text=''.join(paragraph_text(p) for p in paragraphs(doc['tabs'][0]))
    if marker('RU','email_header_2') not in text:
        locations=template_locations(doc)
        tab,start,_=locations['RU','email_header'];end=locations['RU','email_body'][1]
        prefix=email_prefix()
        api.call('POST',DOCS+'/'+file_id+':batchUpdate',{
            'writeControl':{'requiredRevisionId':doc['revisionId']},'requests':[
                {'deleteContentRange':{'range':{'tabId':tab,'startIndex':start,'endIndex':end}}},
                {'insertText':{'location':{'tabId':tab,'index':start},'text':prefix}}]})
        doc=api.document(file_id)
    template_locations(doc)
    return {'template_id':file_id,'url':'https://docs.google.com/document/d/'+file_id+'/edit',
            'email_pairs':3,'tabs':['RU'],'headings':6,'horizontal_rules':5}
