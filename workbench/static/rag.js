// Local knowledge editing and retrieval inspection. All text is rendered escaped.
let knowledgeReleases=[];
async function loadKnowledge(){
  knowledgeReleases=await api('/knowledge/releases');
  const selected=$('#kb-release').value;
  $('#kb-release').innerHTML=knowledgeReleases.map(r=>`<option value="${esc(r.id)}">${esc(r.name)}${r.active?' · 当前':''}</option>`).join('');
  if(knowledgeReleases.some(r=>r.id===selected))$('#kb-release').value=selected;
  else $('#kb-release').value=knowledgeReleases.find(r=>r.active)?.id||'';
  $('#kb-releases').innerHTML=knowledgeReleases.map(r=>`<article class="card version-card"><h3>${esc(r.name)}</h3><p>${esc(r.id)} · ${date(r.created)}</p>${r.active?'<span class="badge completed">用于后续新任务</span>':`<button class="secondary kb-activate" data-release="${esc(r.id)}">用于后续新任务</button>`}</article>`).join('');
  document.querySelectorAll('.kb-activate').forEach(b=>b.onclick=async()=>{try{await post('/knowledge/releases/'+b.dataset.release+'/activate',{});await loadKnowledge();toast('已切换知识版本，已有任务保持原快照')}catch(e){toast(e.message)}});
}
$('#kb-search').onclick=async()=>{
  const b=$('#kb-search');b.disabled=true;
  try{
    const r=await post('/knowledge/search',{query:$('#kb-query').value,service:$('#kb-service').value,release_id:$('#kb-release').value,top_k:3});
    $('#kb-results').innerHTML=`<p class="scenario-note">${esc(r.snapshot.release_id)} · BM25 排名分数不是置信度。</p>`+(r.hits.length?r.hits.map(h=>`<article class="card version-card"><h3>${esc(h.title)}</h3><p>${esc(h.heading)} · 修订 ${esc(h.revision)} · score ${h.score}</p><code>${esc(h.citation_id)}</code><p class="knowledge-passage">${esc(h.content)}</p></article>`).join(''):'<p>没有匹配资料。调查仍需依据实时证据，不编造知识来源。</p>');
  }catch(e){toast(e.message)}finally{b.disabled=false}
};
$('#kb-import').onclick=async()=>{
  try{
    const file=$('#kb-file').files[0];if(!file)throw Error('先选择知识包 JSON 文件');
    if(file.size>500000)throw Error('知识包最多 500KB');
    const r=await post('/knowledge/releases',JSON.parse(await file.text()));
    await loadKnowledge();$('#kb-release').value=r.id;toast('已导入 '+r.chunk_count+' 个片段；检查后可设为新任务知识版本');
  }catch(e){toast(e.message)}
};
$('#kb-evaluate').onclick=async()=>{
  try{
    const r=await post('/knowledge/evaluate',{release_id:$('#kb-release').value});
    $('#kb-evaluation').textContent=JSON.stringify(r,null,2);
  }catch(e){toast(e.message)}
};
loadKnowledge().catch(e=>toast(e.message));
