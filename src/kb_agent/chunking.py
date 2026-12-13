"""Bounded, overlapping local-document chunks for the 512-token CPU embedder."""
def local_chunks(body,max_chars=480,overlap=60):
    result=[];start=0
    while start<len(body):
        end=min(start+max_chars,len(body))
        if end<len(body):
            boundary=max(body.rfind('\n',start+max_chars//2,end),body.rfind(' ',start+max_chars//2,end))
            if boundary>start:end=boundary+1
        chunk=body[start:end].strip()
        if chunk:result.append(chunk)
        if end==len(body):break
        start=max(start+1,end-overlap)
    return result
