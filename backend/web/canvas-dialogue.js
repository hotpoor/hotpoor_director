(() => {
  'use strict';

  window.createCanvasDialogue = ({request, esc, uid, date, changed, showDocuments, usePrompt,
    generationContext, materials, executeGeneration, executeRunTask, generationJobs, canRunGeneration, generationBusy,
    requestedModel, modelPreference, switchMediaModel}) => {
    const $ = selector => document.querySelector(selector);
    const form = $('#canvas-dialogue-form');
    const question = $('#canvas-dialogue-question');
    const key = $('#canvas-dialogue-key');
    const model = $('#canvas-dialogue-model');
    const modelLabel = $('#canvas-dialogue-model-label');
    const modelTrigger = modelLabel.closest('summary');
    const status = $('#canvas-dialogue-status');
    const packSize = $('#canvas-dialogue-pack-size');
    const saveSettings = $('#canvas-dialogue-save-settings');
    const refresh = $('#canvas-dialogue-refresh');
    const send = $('#canvas-dialogue-send');
    const recover = $('#canvas-dialogue-recover');
    const docList = $('#canvas-document-list');
    const docForm = $('#canvas-document-form');
    const docTitle = $('#canvas-document-title');
    const docContent = $('#canvas-document-content');
    const docStatus = $('#canvas-document-status');
    const docNew = $('#canvas-document-new');
    const docChoices = $('#canvas-dialogue-document-choices');
    const referenceCount = $('#canvas-dialogue-reference-count');
    const materialPicker = $('#canvas-dialogue-material-picker');
    const materialChoices = $('#canvas-dialogue-material-choices');
    const materialCount = $('#canvas-dialogue-material-count');
    const maxPreviews = 5;
    const answerMarkup = new Map();
    let scope = null, visible = false, timer;

    function controls() {
      const waiting = Boolean(scope?.saving || scope?.pending || scope?.preparingMedia);
      question.readOnly = Boolean(scope?.saving || scope?.preparingMedia);
      key.disabled = model.disabled = Boolean(scope?.loadingModels || scope?.saving);
      send.disabled = waiting || !scope?.loaded || key.disabled;
      modelLabel.textContent = model.value || '选择模型';
      modelTrigger.title = key.selectedOptions[0]?.textContent || '选择应用 AK';
      modelTrigger.setAttribute('aria-label', model.value ? 'LLM ' + model.value + '，切换模型或应用 AK' : '选择 LLM 和应用 AK');
      saveSettings.disabled = waiting || !scope?.loaded;
      refresh.disabled = Boolean(scope?.loadingModels);
      recover.hidden = !scope?.interrupted;
      recover.disabled = Boolean(scope?.saving);
      const changingDocument = Boolean(scope?.changingDocument);
      docList.disabled = docNew.disabled = changingDocument;
      docTitle.readOnly = docContent.readOnly = changingDocument;
      for (const button of docForm.querySelectorAll('button')) button.disabled = changingDocument;
    }

    function renderMaterials() {
      const selected = scope?.materialIds;
      const images = selected && materialPicker.open ? [...materials().values()].filter(item => item.url && item.mime.startsWith('image/')) : null;
      if (images) {
        const keys = new Set(images.map(item => item.key));
        for (const id of selected) if (!keys.has(id)) selected.delete(id);
      }
      materialCount.hidden = !selected?.size;
      materialCount.textContent = selected?.size || '';
      if (!images) return;
      const markup = images.map(item => `<label><input type="checkbox" value="${esc(item.key)}">
        <img src="${esc(item.url)}" alt="" loading="lazy"><span>${esc(item.name)}</span></label>`).join('');
      if (materialChoices._markup !== markup) {
        materialChoices.innerHTML = markup || '<small>当前画布没有可查看的图片</small>';
        materialChoices._markup = markup;
      }
      for (const input of materialChoices.querySelectorAll('input')) {
        input.checked = selected.has(input.value);
        input.disabled = Boolean(scope.preparingMedia || scope.saving || (!input.checked && selected.size >= maxPreviews));
      }
    }

    async function imagePreview(material) {
      let bitmap;
      try {
        const response = await fetch(material.previewUrl || material.url);
        if (!response.ok) throw Error();
        bitmap = await createImageBitmap(await response.blob());
        const scale = Math.min(1, 768 / Math.max(bitmap.width, bitmap.height));
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#fff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        return {id: material.key, data: canvas.toDataURL('image/jpeg', 0.75)};
      } catch {
        throw Error('无法读取画布图片「' + material.name + '」，请检查图片是否仍可打开');
      } finally { bitmap?.close(); }
    }

    async function prepareMaterials(selected, message) {
      const inventory = [...materials().values()].filter(item => item.url && /^(image|video|audio)\//.test(item.mime));
      const byId = new Map(inventory.map(item => [item.key, item]));
      const previews = [...selected].map(id => byId.get(id));
      if (previews.some(item => !item?.mime.startsWith('image/'))) throw Error('所选图片已从画布移除，请重新选择');
      const named = inventory.filter(item => item.name && message.includes(item.name));
      const ordered = new Map([...previews, ...named, ...inventory].map(item => [item.key, item]));
      const items = [...ordered.values()].slice(0, 400).map(item => ({id: item.key, name: Array.from(item.name).slice(0, 200).join(''), type: item.mime.split('/')[0]}));
      const images = [];
      for (const preview of previews) images.push(await imagePreview(preview));
      return {items, total: inventory.length, images};
    }

    materialPicker.ontoggle = renderMaterials;
    materialChoices.onchange = event => {
      if (!scope || !event.target.matches('input[type=checkbox]')) return;
      const selected = scope.materialIds;
      if (!event.target.checked) selected.delete(event.target.value);
      else if (selected.size < maxPreviews) selected.add(event.target.value);
      renderMaterials();
    };

    function renderModels(preferred = model.value) {
      const profile = scope.keys.find(item => item.id === key.value);
      const models = profile?.models || [];
      model.replaceChildren(...models.map(item => new Option(item.id, item.id)));
      if (models.some(item => item.id === preferred)) model.value = preferred;
      controls();
    }

    function rememberLanguageModel() {
      if (key.value && model.value) modelPreference('llm', [key.value, model.value]);
      controls();
    }

    function selectRequestedLanguageModel(message, switchOnly) {
      const id = requestedModel(message, scope.keys.flatMap(profile => profile.models), switchOnly);
      if (!id) return;
      const profiles = scope.keys.filter(profile => profile.models.some(item => item.id === id));
      key.value = (profiles.find(profile => profile.id === key.value) || profiles[0]).id;
      renderModels(id);
      rememberLanguageModel();
      return id;
    }

    async function loadModels(force = false) {
      const current = scope;
      if (!current || !visible || current.loadingModels) return;
      current.loadingModels = true;
      controls();
      if (force) status.textContent = '正在刷新模型…';
      try {
        const result = await request('/api/dialogue/models' + (force ? '?refresh=1' : ''));
        if (scope !== current) return;
        const [savedKey, savedModel] = modelPreference('llm') || [];
        const previousKey = key.value || savedKey || current.lastKey;
        const previousModel = model.value || savedModel || current.lastModel;
        current.keys = result.keys;
        key.replaceChildren(...result.keys.map(item => new Option(item.name, item.id)));
        if (previousKey && result.keys.some(item => item.id === previousKey)) key.value = previousKey;
        else if (!previousKey) key.value = result.keys.find(item => item.models.length)?.id || key.value;
        else key.selectedIndex = -1;
        renderModels(previousKey === key.value ? previousModel : '');
        if (previousKey === key.value && previousModel && model.value !== previousModel) model.selectedIndex = -1;
        status.textContent = result.errors?.[0]?.message || (!result.keys.some(item => item.models.length) ? '请在 service-inference 设置中启用有语言模型的应用 AK' : '');
      } catch (error) {
        if (scope === current) status.textContent = error.message;
      } finally {
        current.loadingModels = false;
        if (scope === current) controls();
      }
    }

    function schedule(delay = 1200) {
      clearTimeout(timer);
      if ((visible || scope?.automaticGeneration.size) && scope?.pending && !scope.interrupted && !scope.saving) {
        timer = setTimeout(() => loadConversation(scope), delay);
      }
    }

    function receive(current, response, earlier = false) {
      const body = response.body;
      if (!earlier && current.latestPack && body.pack_id !== current.latestPack && body.prev_id !== current.latestPack) {
        current.turns.clear();
        answerMarkup.clear();
        current.oldestPack = null;
      }
      for (const turn of body.turns) {
        current.turns.set(turn.id, turn);
        const id = turn.generation_plan?.run_id;
        if (!id) continue;
        const auto = current.automaticGeneration.has(turn.id);
        const selections = current.automaticGeneration.get(turn.id);
        current.automaticGeneration.delete(turn.id);
        if (!current.runs.has(id) || auto) void discoverRun(current, id, auto, selections);
      }
      if (!earlier) {
        for (const turn of body.turns) {
          if (turn.status === 'running' || !current.automaticGeneration.has(turn.id)) continue;
          const selections = current.automaticGeneration.get(turn.id);
          current.automaticGeneration.delete(turn.id);
          if (turn.generation_plan) void runGeneration(current, turn, selections);
        }
      }
      if (earlier || !current.oldestPack || current.oldestPack === body.pack_id) {
        current.oldestPack = body.pack_id;
        current.older = body.prev_id;
      }
      if (!earlier) {
        if (!current.loaded) {
          packSize.value = body.pack_size;
          current.lastKey = body.last_credential_id;
          current.lastModel = body.last_model;
        }
        current.loaded = true;
        current.latestPack = body.pack_id;
        current.pending = body.pending_id;
        current.interrupted = body.interrupted;
      }
      changed();
      controls();
    }

    async function loadConversation(current) {
      if (!current || current.loading || current.saving) return;
      current.loading = true;
      const revision = current.revision;
      try {
        const response = await request(current.path);
        if (scope === current && current.revision === revision) receive(current, response);
      } catch (error) {
        if (scope === current) status.textContent = error.message;
      } finally {
        current.loading = false;
        if (scope === current) schedule();
      }
    }

    async function loadOlder() {
      const current = scope;
      if (!current?.older || current.loadingOlder) return;
      current.loadingOlder = true;
      try {
        const response = await request(current.path + '?cursor=' + current.older);
        if (scope === current) receive(current, response, true);
      } catch (error) {
        if (scope === current) status.textContent = error.message;
      } finally {
        current.loadingOlder = false;
      }
    }

    async function runGeneration(current, turn, selections) {
      if (!turn?.generation_plan || current.generationProgress.get(turn.id)?.busy) return;
      selections ??= current.generationProgress.get(turn.id)?.selections;
      const report = message => {
        current.generationProgress.set(turn.id, {busy: true, message, selections});
        if (scope === current) changed();
      };
      report('正在准备生成…');
      try {
        await executeGeneration(turn, report, selections);
        current.generationProgress.delete(turn.id);
      } catch (error) {
        current.generationProgress.set(turn.id, {error: error.message || '提交生成失败', selections});
      }
      if (scope === current) changed();
    }

    function generationRequests(turn) {
      const plan = turn.generation_plan;
      return plan.images || [{request_id: turn.id, prompt: plan.prompt}];
    }

    const failedJob = job => ['failed', 'cancelled'].includes(job?.body.status);

    function runProgress(run, jobs) {
      const tasks = run.stages.flat();
      const completed = tasks.filter(task => jobs.get(task.request_id)?.body.status === 'completed').length;
      const index = run.stages.findIndex(stage => stage.some(task => jobs.get(task.request_id)?.body.status !== 'completed'));
      const stage = run.stages[index] || [];
      const failed = stage.some(task => failedJob(jobs.get(task.request_id)));
      const review = run.state === 'running' && run.pause_between_stages && index > run.through_stage;
      return {completed, index, failed, review, next: stage.find(task => !jobs.has(task.request_id))};
    }

    function runUrl(current, id = '') {
      return `/api/projects/${current.projectId}/generation-runs${id ? '/' + id : ''}`;
    }

    async function loadActiveRuns(current) {
      try {
        const {runs} = await request(runUrl(current));
        if (scope !== current) return;
        for (const {id, run} of runs) rememberRun(current, id, run);
        changed();
        scheduleRuns(current);
      } catch (error) {
        if (scope === current && !status.textContent) status.textContent = error.message;
      }
    }

    function rememberRun(current, id, run) {
      if (run.revision >= (current.runs.get(id)?.revision ?? 0)) current.runs.set(id, run);
    }

    function updateRun(current, id, run) {
      if (scope !== current) return;
      rememberRun(current, id, run);
      changed();
      scheduleRuns(current);
    }

    async function readRun(current, id) {
      try {
        const run = await request(runUrl(current, id));
        updateRun(current, id, run);
        return run;
      } catch (error) {
        if (scope === current) {
          current.runErrors.set(id, error.message);
          changed();
        }
      }
    }

    async function changeRun(current, id, action, data = {}) {
      const run = current.runs.get(id);
      if (!run || scope !== current || current.runControls.has(id)) return;
      current.runControls.add(id);
      changed();
      try {
        const updated = await request(runUrl(current, id), {revision: run.revision, action, ...data});
        current.runErrors.delete(id);
        updateRun(current, id, updated);
      } catch (error) {
        if (error.status === 409) await readRun(current, id);
        current.runErrors.set(id, error.message);
      } finally {
        current.runControls.delete(id);
        if (scope === current) {
          changed();
          scheduleRuns(current);
        }
      }
    }

    async function discoverRun(current, id, auto, selections) {
      if (current.runLoads.has(id)) return;
      current.runLoads.add(id);
      try {
        const run = await readRun(current, id);
        if (run?.state === 'ready' && auto) await changeRun(current, id, 'resume', {selections});
      } finally {
        current.runLoads.delete(id);
      }
    }

    function scheduleRuns(current, delay = 0) {
      if (scope !== current || current.dispatching || current.runTimer) return;
      current.runTimer = setTimeout(() => {
        current.runTimer = null;
        void advanceRun(current);
      }, delay);
    }

    async function advanceRun(current) {
      if (scope !== current || current.dispatching || !canRunGeneration()) return;
      const jobs = generationJobs();
      for (const [id, run] of current.runs) {
        if (run.state !== 'running' || current.runControls.has(id) || current.runErrors.has(id)) continue;
        const {next, failed, review} = runProgress(run, jobs);
        if (!next || failed || review) continue;
        if (generationBusy()) {
          scheduleRuns(current, 400);
          return;
        }
        current.dispatching = id;
        changed();
        try {
          await executeRunTask(id, run, next, message => {
            current.runMessage = message;
            if (scope === current) changed();
          });
        } catch (error) {
          if (scope === current) {
            const latest = error.status === 409 ? await readRun(current, id) : current.runs.get(id);
            if (latest?.revision === run.revision) {
              await changeRun(current, id, 'pause');
              current.runErrors.set(id, error.message || '提交生成失败');
            }
          }
        } finally {
          current.dispatching = null;
          current.runMessage = '';
          if (scope === current) {
            changed();
            scheduleRuns(current);
          }
        }
        return;
      }
    }

    async function controlRun(id, action, taskId) {
      const current = scope, run = current?.runs.get(id);
      if (!current) return;
      if (action === 'refresh') {
        current.runErrors.delete(id);
        await discoverRun(current, id, false);
        return;
      }
      if (!run) return;
      if (action === 'edit' || action === 'retry') {
        const task = run.stages.flat().find(item => item.id === taskId);
        if (!task) return;
        const prompt = await window.directorDialogs.prompt('可基于本轮已生成的画面调整提示词。', {
          title: `${action === 'retry' ? '准备重试' : '编辑提示词'} · ${task.id}`,
          value: task.prompt, multiline: true, acceptLabel: '保存'
        });
        if (prompt === null || scope !== current) return;
        if (current.runs.get(id)?.revision !== run.revision) {
          current.runErrors.set(id, '生成流程已变更，请重新编辑');
          changed();
          return;
        }
        await changeRun(current, id, action, {task: taskId, prompt});
        return;
      }
      const selections = run.selections ?? generationContext('').selections;
      await changeRun(current, id, action, action === 'resume' ? {selections} : {});
    }

    function renderRun(turn, canGenerate, jobs) {
      const id = turn.generation_plan.run_id, run = scope.runs.get(id);
      const error = scope.runErrors.get(id);
      const button = (action, label, task = '') => canGenerate
        ? `<button type="button" class="quiet" data-dialogue-run="${esc(id)}" data-run-action="${action}" data-run-task="${esc(task)}"${scope.runControls.has(id) ? ' disabled' : ''}>${esc(label)}</button>` : '';
      if (!run) return error ? `<p class="canvas-response-state" data-state="error">${esc(error)}</p>${button('refresh', '重新加载进度')}`
        : '<p class="canvas-response-state" data-state="pending">正在读取生成进度…</p>';
      const {completed, index, failed, review} = runProgress(run, jobs);
      const tasks = run.stages.flat();
      const done = index === -1;
      const active = run.state === 'running' && !review && !error;
      const running = tasks.filter(task => jobs.has(task.request_id) && !failedJob(jobs.get(task.request_id)) &&
        jobs.get(task.request_id).body.status !== 'completed').length;
      let label = '待提交';
      if (done) label = '已完成';
      else if (failed) label = '有任务失败';
      else if (review) label = '等待确认下一阶段';
      else if (run.state === 'paused' || error) label = '已暂停';
      else if (active) label = `阶段 ${index+1}/${run.stages.length} 生成中`;
      return `<section class="canvas-generation-run" data-generation-run="${esc(id)}">
        <div class="canvas-dialogue-turn-actions"><small class="canvas-turn-meta" role="status">${esc(label)} · 已完成 ${completed}/${tasks.length}${running ? ` · 进行中 ${running}` : ''}</small>
          ${done ? '' : (active ? button('pause', '暂停后续') : (!failed ? button('resume', run.state === 'ready' ? '开始生成' : '继续生成') : ''))}</div>
        ${error ? `<p class="canvas-response-state" data-state="error">${esc(error)}</p>` : ''}
        ${scope.dispatching === id && scope.runMessage ? `<p class="canvas-response-state" data-state="pending">${esc(scope.runMessage)}</p>` : ''}
        ${run.stages.map((stage, ordinal) => `<div class="canvas-run-stage"><small>阶段 ${ordinal+1}</small>
          ${stage.map(task => {
            const job = jobs.get(task.request_id);
            const status = job?.body.status;
            const caption = !job ? '待提交' : status === 'failed' ? '生成失败' : status === 'cancelled' ? '已停止' : status === 'completed' ? '已完成' : '进行中';
            const refs = task.references.filter(ref => ref.task).map(ref => `${ref.task} 第 ${ref.output_index+1} 项`);
            return `<div class="canvas-run-task"><span>${esc(task.id)} · ${caption}${refs.length ? ` · 引用 ${esc(refs.join('、'))}` : ''}</span>
              ${failedJob(job) ? button('retry', '修改并重试', task.id) : !job && !active ? button('edit', '编辑提示词', task.id) : ''}</div>`;
          }).join('')}
        </div>`).join('')}
      </section>`;
    }

    function renderDocuments() {
      const current = scope;
      const options = current.documents;
      docList.replaceChildren(new Option('选择文档', ''), ...options.map(row => new Option(row.body.title, row.block_id)));
      docList.value = current.document?.body.revision ? current.document.block_id : '';
      docChoices.replaceChildren();
      for (const row of options) {
        const label = document.createElement('label');
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = row.block_id;
        input.checked = current.references.has(row.block_id);
        label.append(input, row.body.title);
        docChoices.append(label);
      }
      if (!options.length) docChoices.textContent = '暂无项目文档';
      renderReferenceCount();
    }

    function renderReferenceCount() {
      const count = scope?.references.size || 0;
      referenceCount.textContent = count || '';
      referenceCount.hidden = !count;
      referenceCount.closest('summary').setAttribute('aria-label', count ? `本轮引用文档，已选 ${count} 份` : '本轮引用文档');
    }

    async function loadDocuments(current = scope) {
      if (!current) return;
      const {documents} = await request(current.path + '/documents');
      if (scope !== current) return;
      current.documents = documents;
      renderDocuments();
    }

    function editDocument(current, row) {
      current.document = row;
      docForm.hidden = !row;
      docTitle.value = row?.body.title || '';
      docContent.value = row?.body.content || '';
      docList.value = row?.body.revision ? row.block_id : '';
      docStatus.textContent = '';
    }

    function dirtyDocument() {
      const saved = scope?.document?.body;
      return Boolean(saved && (docTitle.value !== saved.title || docContent.value !== saved.content));
    }

    async function confirmDocumentSwitch(current) {
      const allowed = !dirtyDocument() || await window.directorDialogs.confirm('放弃当前文档草稿？', {
        title: '切换文档', acceptLabel: '放弃草稿'
      });
      return allowed && scope === current && !current.changingDocument;
    }

    async function startDocument(content = '', title = '') {
      const current = scope;
      if (!current || !await confirmDocumentSwitch(current)) return;
      showDocuments();
      editDocument(current, {block_id: uid(), body: {title: '', content: ''}});
      docTitle.value = title;
      docContent.value = content;
      docTitle.focus();
    }

    async function post(current, data) {
      current.saving = true;
      current.revision++;
      controls();
      try {
        const response = await request(current.path, data);
        if (scope === current) {
          receive(current, response);
          return response.body;
        }
      } catch (error) {
        if (scope === current) status.textContent = error.message;
        if (data.request_id && error.status && error.status < 500) {
          current.retry = null;
          current.automaticGeneration.delete(data.request_id);
        }
      } finally {
        current.saving = false;
        if (scope === current) {
          controls();
          schedule();
        }
      }
    }

    key.onchange = () => { renderModels(); rememberLanguageModel(); };
    model.onchange = rememberLanguageModel;
    refresh.onclick = () => loadModels(true);
    saveSettings.onclick = async () => {
      const current = scope;
      if (!current || current.saving || !packSize.reportValidity()) return;
      const body = await post(current, {action: 'configure', pack_size: packSize.valueAsNumber});
      if (body && scope === current) {
        packSize.value = body.pack_size;
        status.textContent = '分包设置已保存';
        const settings = $('#canvas-dialogue-settings');
        const restoreFocus = settings.contains(document.activeElement);
        settings.open = false;
        if (restoreFocus) settings.querySelector('summary').focus();
      }
    };
    recover.onclick = () => post(scope, {action: 'acknowledge'});
    question.onkeydown = event => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing && !send.disabled) {
        event.preventDefault();
        form.requestSubmit();
      }
    };
    form.onsubmit = async event => {
      event.preventDefault();
      const current = scope;
      if (!current || send.disabled || !question.value.trim()) return;
      const switchedMedia = switchMediaModel(question.value);
      const switchedLanguage = !switchedMedia && selectRequestedLanguageModel(question.value, true);
      if (switchedMedia || switchedLanguage) {
        question.value = '';
        status.textContent = switchedMedia || '已切换 LLM 为 ' + switchedLanguage;
        return;
      }
      selectRequestedLanguageModel(question.value);
      if (!key.value || !model.value) {
        status.textContent = '请先选择可用的 LLM 和应用 AK';
        return;
      }
      const data = {question: question.value, credential_id: key.value, model: model.value, document_ids: [...current.references]};
      const {context, selections} = generationContext(question.value);
      const signature = JSON.stringify([data, context?.requested_model, selections, [...current.materialIds]]);
      if (current.retry?.signature !== signature) {
        current.preparingMedia = true;
        controls();renderMaterials();
        if (current.materialIds.size) status.textContent = '正在准备图片预览…';
        try {
          const materialContext = await prepareMaterials(current.materialIds, data.question);
          if (scope !== current) return;
          if (current.retry) current.automaticGeneration.delete(current.retry.id);
          current.retry = {signature, id: uid(), context, selections, materialContext};
        } catch (error) {
          if (scope === current) status.textContent = error.message;
          return;
        } finally {
          current.preparingMedia = false;
          if (scope === current) { controls();renderMaterials(); }
        }
      }
      const {id: requestId, context: savedContext, selections: savedSelections, materialContext} = current.retry;
      if (savedContext) current.automaticGeneration.set(requestId, savedSelections);
      status.textContent = '正在提交…';
      if (!await post(current, {...data, request_id: requestId, generation_context: savedContext, material_context: materialContext}) || scope !== current) return;
      current.retry = null;
      current.references.clear();
      current.materialIds.clear();
      renderDocuments();
      renderMaterials();
      question.value = '';
      status.textContent = '';
    };

    docChoices.onchange = event => {
      if (!scope || !event.target.matches('input[type=checkbox]')) return;
      if (event.target.checked) scope.references.add(event.target.value);
      else scope.references.delete(event.target.value);
      renderReferenceCount();
    };
    $('#canvas-dialogue-documents').ontoggle = async event => {
      if (!event.target.open) return;
      const current = scope;
      try { await loadDocuments(current); }
      catch (error) { if (scope === current) status.textContent = error.message; }
    };
    docNew.onclick = () => startDocument();
    docList.onchange = async () => {
      const current = scope, id = docList.value;
      docList.value = current.document?.body.revision ? current.document.block_id : '';
      if (!id || !await confirmDocumentSwitch(current)) return;
      current.changingDocument = true;
      controls();
      try {
        const row = await request(current.path + '/documents/' + id);
        if (scope === current) editDocument(current, row);
      } catch (error) {
        if (scope === current) docStatus.textContent = error.message;
      } finally {
        current.changingDocument = false;
        if (scope === current) controls();
      }
    };
    $('#canvas-document-use').onclick = () => usePrompt(docContent.value);
    docForm.onsubmit = async event => {
      event.preventDefault();
      const current = scope, document = current?.document;
      if (!document || current.changingDocument) return;
      const {revision} = document.body;
      const path = current.path + '/documents';
      const data = {title: docTitle.value, content: docContent.value};
      current.changingDocument = true;
      controls();
      try {
        const row = revision
          ? await request(path + '/' + document.block_id, {...data, revision})
          : await request(path, {...data, request_id: document.block_id});
        if (scope !== current) return;
        editDocument(current, row);
        docStatus.textContent = '文档已保存';
        await loadDocuments(current);
      } catch (error) {
        if (scope === current) docStatus.textContent = error.message;
      } finally {
        current.changingDocument = false;
        if (scope === current) controls();
      }
    };

    function openProject(projectId) {
      if (!scope) {
        scope = {projectId, path: '/api/dialogue/canvas/' + projectId, keys: [], turns: new Map(), documents: [], references: new Set(), materialIds: new Set(),
          revision: 0, automaticGeneration: new Map(), generationProgress: new Map(), runs: new Map(),
          runControls: new Set(), runLoads: new Set(), runErrors: new Map()};
        controls();
      }
      return scope;
    }

    return {
      openProject(projectId) { void loadActiveRuns(openProject(projectId)); },
      async open(projectId) {
        visible = true;
        const current = openProject(projectId);
        await loadConversation(current);
        if (scope === current && !form.hidden) loadModels();
      },
      hide() { visible = false; schedule(); },
      reset() {
        visible = false;
        clearTimeout(timer);
        clearTimeout(scope?.runTimer);
        scope = null;
        status.textContent = docStatus.textContent = question.value = '';
        packSize.value = 50;
        key.replaceChildren();
        model.replaceChildren();
        docList.replaceChildren();
        docChoices.replaceChildren();
        materialChoices.replaceChildren();
        materialChoices._markup = undefined;
        docForm.hidden = true;
        for (const tool of form.querySelectorAll('.canvas-composer-tool')) tool.open = false;
        answerMarkup.clear();
        renderReferenceCount();
        renderMaterials();
        controls();
      },
      activate() { if (scope?.loaded && !scope.keys.length) loadModels(); },
      refreshModels() { if (visible) return loadModels(); },
      refreshMaterials: renderMaterials,
      refreshMaterials: renderMaterials,
      async openDocuments() {
        const current = scope;
        try { await loadDocuments(current); }
        catch (error) { if (scope === current) docStatus.textContent = error.message; }
      },
      earlier: () => scope?.older,
      history(canGenerate, jobs) {
        if (!scope) return [];
        const runIds = new Set();
        const turns = [...scope.turns.values()].map(turn => {
          const id = esc(turn.id);
          const phase = turn.phase === 'summarizing' ? turn.summary_progress || '正在总结历史…' : '正在回答…';
          const state = turn.status === 'running' ? 'pending' : 'error';
          let generation = '';
          if (turn.generation_plan?.run_id) {
            runIds.add(turn.generation_plan.run_id);
            generation = renderRun(turn, canGenerate, jobs);
          } else if (turn.generation_plan) {
            const progress = scope.generationProgress.get(turn.id);
            const requests = generationRequests(turn);
            const submitted = requests.filter(item => jobs.has(item.request_id)).length;
            const remaining = requests.length - submitted;
            const label = turn.generation_plan.model.replace(/^si:/, '');
            const submitLabel = submitted ? `继续提交剩余 ${remaining} 张` : requests.length > 1 ?
              `提交 ${requests.length} 张图片 · ${label}` : `提交生成 · ${label}`;
            const submittedLabel = requests.length > 1 ? `已提交 ${submitted}/${requests.length} 张 · ${label}` : `已交给 ${label} 生成`;
            generation = `<div class="canvas-dialogue-turn-actions">
              ${canGenerate && remaining && !progress?.busy ? `<button type="button" class="quiet" data-dialogue-generate="${id}">${esc(submitLabel)}</button>` : ''}
              ${submitted ? `<small class="canvas-turn-meta">${esc(submittedLabel)}</small>` : ''}
              ${remaining && progress ? `<p class="canvas-response-state" data-state="${progress.error ? 'error' : 'pending'}" role="status">${esc(progress.error || progress.message)}</p>` : ''}
            </div>`;
          }
          let answer = answerMarkup.get(turn.id);
          if (turn.answer && answer === undefined) {
            answer = window.DOMPurify.sanitize(window.marked.parse(turn.answer, {breaks: true}), {
              ALLOWED_TAGS: ['p', 'br', 'hr', 'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'ul', 'ol', 'li',
                'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'a'],
              ALLOWED_ATTR: ['href', 'title', 'start'], ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false
            });
            answerMarkup.set(turn.id, answer);
          }
          return {time: turn.created_at, images: turn.generation_plan?.images, markup: `<article class="canvas-dialogue-turn" data-dialogue-turn="${id}">
            <p class="generation-chat-message">${esc(turn.question)}</p>
            ${turn.documents?.length ? `<div class="canvas-turn-refs" aria-label="本轮引用文档">${turn.documents.map(doc => `<span title="版本 ${esc(doc.revision)}">${esc(doc.title)}</span>`).join('')}</div>` : ''}
            ${turn.material_previews?.length ? `<div class="canvas-turn-refs" aria-label="本轮查看图片">${turn.material_previews.map(item => `<span>${esc(item.name)}</span>`).join('')}</div>` : ''}
            <small class="canvas-turn-meta" title="${esc(turn.key_name)}"><strong class="canvas-turn-model">${esc(turn.model)}</strong><time>${date(turn.created_at)}</time></small>
            ${generation || (turn.answer ? `<div class="canvas-dialogue-answer">${answer || esc(turn.answer)}</div><div class="canvas-dialogue-turn-actions">
              ${canGenerate ? `<button type="button" class="quiet" data-dialogue-prompt="${id}">用作提示词</button>` : ''}
              <button type="button" class="quiet" data-dialogue-save-document="${id}">保存为文档</button></div>` :
              `<p class="canvas-response-state" data-state="${state}" role="status">${esc(turn.error || phase)}</p>`)}
          </article>`};
        });
        for (const [id, run] of scope.runs) {
          if (runIds.has(id)) continue;
          turns.push({time: run.created_at, images: run.stages.flat(), markup: `
            <article class="canvas-dialogue-turn" data-dialogue-turn="${esc(id)}">
              <p class="generation-chat-message">${esc(run.question || '分阶段生成')}</p>
              ${renderRun({generation_plan: {run_id: id}}, canGenerate, jobs)}
            </article>`});
        }
        return turns;
      },
      loadOlder,
      startDocument,
      generationRequests,
      controlRun,
      jobsChanged: () => scope && scheduleRuns(scope),
      submitGeneration: id => scope && runGeneration(scope, scope.turns.get(id)),
      turn: id => scope?.turns.get(id)
    };
  };
})();
