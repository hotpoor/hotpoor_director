const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../backend/web/studio.js'),'utf8');
const chunk=(start,end)=>source.slice(source.indexOf('  function '+start),source.indexOf('  function '+end));
const ctx=vm.createContext({URL,esc:s=>String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;')});
vm.runInContext(chunk('publicMediaUrl(','outputUrl(')+chunk('mediaSource(','jobMedia('),ctx);
test('pending generated links are clickable during transfer, including existing jobs',()=>{
 for(const field of ['source_outputs','pending_outputs']){
  const html=ctx.pendingOutputSources({body:{outputs:[],[field]:['https://provider.example/result.mp4?token=temporary']}});
  assert.match(html,/href="https:\/\/provider.example\/result.mp4\?token=temporary"/);
  assert.match(html,/打开 \/ 下载/);assert.match(html,/转存仍在继续/);
  assert.match(html,/rel="noopener noreferrer"/);
 }
});
test('archived outputs replace pending links, unsafe URLs are omitted',()=>{
 assert.equal(ctx.pendingOutputSources({body:{outputs:[{remote_url:'https://cloud.example/video.mp4'}],source_outputs:['https://provider.example/video.mp4']}}),'');
 assert.equal(ctx.pendingOutputSources({body:{outputs:[],pending_outputs:['javascript:alert(1)','data:text/html,bad','/internal']}}),'');
});

test('completed results keep both archive and provider URLs with expiry notice and received time',()=>{
 const html=ctx.outputSources({body:{provider:'service-inference',source_received_at:1700000000000,outputs:[{remote_url:'https://cloud.example/archive.mp4'}],source_outputs:['https://provider.example/original.mp4']}});
 assert.match(html,/https:\/\/cloud.example\/archive.mp4/);assert.match(html,/https:\/\/provider.example\/original.mp4/);
 assert.match(html,/可能存在时效/);assert.match(html,/收到时间/);
});
test('stage timestamps show measured intervals and unavailable history is explicit',()=>{
 const html=ctx.generationTimeline({provider:'service-inference',generation_timeline:[{stage:'source_received',at:1700000000000},{stage:'reading_output',at:1700000001250},{stage:'archived',at:1700000003500}]});
 assert.match(html,/1\.250 秒/);assert.match(html,/2\.250 秒/);assert.match(html,/归档完成/);assert.match(html,/<time datetime=/);
 assert.match(ctx.generationTimeline({provider:'service-inference'}),/未记录/);
 const saved=ctx.generationTimeline({provider:'service-inference',status:'completed',generation_timeline:[
  {stage:'transfer_failed',reason:'读取超时 <unsafe>',at:1700000001250},
  {stage:'retry_transfer',at:1700000002250},{stage:'archived',at:1700000003500}]});
 assert.match(saved,/转存失败 · 读取超时/);assert.doesNotMatch(saved,/<unsafe>/);
 assert.match(saved,/手动重试转存/);assert.match(saved,/归档完成/);
});

const videoJob=(overrides={})=>({block_id:'a'.repeat(32),createtime:1700000000000,updatetime:10,body:{
 provider:'service-inference',project_id:'b'.repeat(32),status:'failed',transfer_status:'failed',type:'video',outputs:[],
 output_storage:'cloud',storage_profile_id:'storage',storage_profile_fingerprint:'pinned',
 source_outputs:['https://provider.example/video.mp4?token=temporary'],source_received_at:1700000000000,...overrides
}});
function transferUI(row=videoJob()){
 const project={block_id:row.body.project_id,permission:{role:'editor',can_generate:false}};
 const message={},button={closest:()=>({querySelector:()=>message})};
 const requests=[],updates=[];
 const context=vm.createContext({URL,esc:ctx.esc,date:time=>new Date(time).toISOString(),window:{},
  state:{project,history:[row],models:[]},document:{querySelectorAll:()=>[button]},reorderAvailable:true,
  request:(path,body)=>new Promise((resolve,reject)=>requests.push({path,body,resolve,reject})),
  receiveJobHistory:update=>updates.push(update)
 });
 vm.runInContext(chunk('publicMediaUrl(','outputUrl(')+chunk('mediaSource(','jobMedia('),context);
 return {context,project,button,message,requests,updates,row};
}
test('CDN wait shows the original video and a countdown without offering a manual retry',()=>{
 const {context:ui,row}=transferUI(videoJob({status:'running',transfer_status:null,remote_status:'waiting_for_cdn',
   progress:{phase:'saving',transfer_at:1700000030000}}));
 assert.equal(ui.transferLabel(row.body),'等待转存');
 const html=ui.pendingOutputSources(row);
 assert.match(html,/视频已生成，等待转存/);
 assert.match(html,/30 秒/);
 assert.match(html,/打开 \/ 下载/);
 assert.doesNotMatch(html,/再存一次|重新转存中|转存失败/);
 const clock={dataset:{transferAt:'1700000030000'}};
 ui.document.querySelectorAll=()=>[clock];
 ui.elapsedTicker=1;
 ui.Date={now:()=>1700000012200};
 vm.runInContext(source.slice(source.indexOf('  function updateElapsedClocks('),source.indexOf('  let draftExpiryTimer')),ui);
 ui.updateElapsedClocks();
 assert.equal(clock.textContent,'18 秒后自动转存');
 ui.Date.now=()=>1700000030200;
 ui.updateElapsedClocks();
 assert.equal(clock.textContent,'准备转存…');
 row.body.remote_status='reading_output';
 assert.equal(ui.transferLabel(row.body),'');
});
test('a failed video transfer exposes the cause, manual download and retry without regenerating',()=>{
 const {context:ui,project,row}=transferUI(videoJob({error:'<img onerror="unsafe"> 链接失效'}));
 for(const role of ['owner','admin','editor']){
  project.permission.role=role;
  const html=ui.pendingOutputSources(row);
  assert.match(html,/转存失败/);assert.match(html,/链接失效/);assert.doesNotMatch(html,/<img/);
  assert.match(html,/再存一次/);assert.match(html,/不会重新生成/);
  assert.ok(html.includes('data-retry-transfer="'+row.block_id+'"'));
  assert.match(html,/data-copy-source/);assert.match(html,/打开 \/ 下载/);
 }
 const album=ui.transferNotice(videoJob({source_outputs:[{url:row.body.source_outputs[0],album_index:0}]}));
 assert.match(album,/自动转存已停止/);assert.match(album,/手动下载结果 1/);assert.match(album,/再存一次/);
 assert.match(ui.transferNotice(videoJob({source_outputs:[],pending_outputs:row.body.source_outputs})),/再存一次/);
});
test('only failed cloud video transfers with a pinned original destination and an editable project can retry',()=>{
 const {context:ui,project,row}=transferUI();
 for(const patch of [{status:'completed'},{transfer_status:null},{provider:'comfyui'},{type:'image'},
  {output_storage:'local'},{storage_profile_id:null},{storage_profile_fingerprint:''},{imported:true},
  {outputs:[{}]},{source_outputs:[]},{source_outputs:['javascript:alert(1)']},{project_id:'other'},
  {pending_outputs:['https://provider.example/good.mp4',null]},{source_outputs:Array(16).fill('https://provider.example/out.mp4')}]){
  assert.doesNotMatch(ui.pendingOutputSources(videoJob(patch)),/data-retry-transfer/,JSON.stringify(patch));
 }
 for(const role of ['viewer','commenter']){
  project.permission.role=role;
  assert.doesNotMatch(ui.transferNotice(row),/再存一次/);
  assert.match(ui.transferNotice(row),/手动下载/);
 }
 project.permission=null;
 assert.match(ui.transferNotice(row),/再存一次/);
 ui.window.directorPublicShare=true;
 assert.doesNotMatch(ui.transferNotice(row),/再存一次/);
});
test('one POST retries storage only, merges the returned job and retains the manual link while running',async()=>{
 const {context:ui,row,button,requests,updates}=transferUI();
 const pending=ui.retryTransfer(row);
 await ui.retryTransfer(row);
 assert.equal(requests.length,1);assert.equal(button.disabled,true);
 assert.equal(requests[0].path,'/api/generations/'+row.block_id+'/retry-transfer');
 assert.equal(JSON.stringify(requests[0].body),'{}');
 const retry=videoJob({status:'running',transfer_status:'retrying',generation_timeline:[{stage:'retry_transfer',at:1700000100000}]});
 requests[0].resolve(retry);await pending;
 assert.equal(updates.length,1);assert.equal(updates[0].changed[0],retry);assert.equal(updates[0].reorder_available,true);
 assert.match(ui.transferNotice(retry),/重新转存中/);assert.match(ui.transferNotice(retry),/手动下载/);
 assert.doesNotMatch(ui.transferNotice(retry),/再存一次/);
 assert.match(ui.generationTimeline(retry.body),/手动重试转存/);
});
test('retry errors stay visible and a response cannot overwrite a different project or newer live history',async()=>{
 const {context:ui,row,button,message,requests,updates}=transferUI();
 const failed=ui.retryTransfer(row);
 requests[0].reject(Error('原存储配置已修改'));await failed;
 assert.equal(button.disabled,false);assert.match(message.textContent,/原存储配置已修改/);
 const late=ui.retryTransfer(row);
 ui.state.history=[{...videoJob({status:'completed',outputs:[{}]}),updatetime:21}];
 requests[1].resolve({...row,updatetime:20});await late;
 assert.equal(updates.length,0);
 ui.state.history=[row];
 const switched=ui.retryTransfer(row);
 ui.state.project={block_id:'other'};
 requests[2].resolve({...row,updatetime:30});await switched;
 assert.equal(updates.length,0);
});
test('another active job on the card cannot hide or take over the selected failed transfer',()=>{
 const {context:ui,row}=transferUI(videoJob({card_id:'card',params:{prompt:'test'},usage:{},error:'转存超时'}));
 const other=structuredClone(row);other.block_id='c'.repeat(32);other.createtime=1700000000000;
 Object.assign(other.body,{status:'running',transfer_status:null,error:null,source_outputs:['https://example.org/other.mp4']});
 ui.state.history=[other,row];
 const preview={scrollTop:0},details={scrollTop:0},progress={querySelector:()=>null};
 const target={querySelectorAll:()=>[],closest:selector=>selector==='.card-content'?preview:{querySelector:()=>progress},querySelector:()=>details};
 const template=target;
 Object.assign(ui,{document:{querySelector:()=>target,createElement:()=>template},cloudPhase:()=>'',elapsedText:()=>'1 秒',
  updateElapsedClocks(){},costTotals(){},costText(){},parameterSummary(){},formatDuration(){},historyMaterials(){},
  updateResultParts(){},refreshDraftExpiry(){},paintGenerationFeedback(){}});
 vm.runInContext(chunk('renderResults(','historyByCard('),ui);
 ui.renderResults({id:'card',type:'video',selected:row.block_id});
 assert.ok(template.innerHTML.includes('data-retry-transfer="'+row.block_id+'"'));
 assert.doesNotMatch(template.innerHTML,/other\.mp4/);
 assert.ok(template.innerHTML.indexOf('转存超时')<template.innerHTML.indexOf('class="history-details"'));
 assert.match(progress.innerHTML,/data-started="1700000000000"/);
 ui.state.history=[row];
 Object.assign(row.body,{status:'running',transfer_status:'retrying',transfer_started_at:1700000123000,error:null});
 ui.renderResults({id:'card',type:'video',selected:row.block_id});
 assert.match(progress.innerHTML,/data-started="1700000123000"/);
 assert.match(template.innerHTML,/重新转存中/);
 assert.doesNotMatch(template.innerHTML,/data-retry-transfer/);
});
