(() => {
  'use strict';

  window.createCanvasDialogue = ({request, esc, uid, date, changed, showDocuments, usePrompt,
    generationContext, executeGeneration, requestedModel, modelPreference, switchMediaModel}) => {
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
    const answerMarkup = new Map();
    let scope = null, visible = false, timer;

    function controls() {
      const waiting = Boolean(scope?.saving || scope?.pending);
      question.readOnly = Boolean(scope?.saving);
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
      for (const turn of body.turns) current.turns.set(turn.id, turn);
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
      const signature = JSON.stringify([data, context?.requested_model, selections]);
      if (current.retry?.signature !== signature) {
        if (current.retry) current.automaticGeneration.delete(current.retry.id);
        current.retry = {signature, id: uid(), context, selections};
      }
      const {id: requestId, context: savedContext, selections: savedSelections} = current.retry;
      if (savedContext) current.automaticGeneration.set(requestId, savedSelections);
      status.textContent = '正在提交…';
      if (!await post(current, {...data, request_id: requestId, generation_context: savedContext}) || scope !== current) return;
      current.retry = null;
      current.references.clear();
      renderDocuments();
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

    return {
      async open(projectId) {
        visible = true;
        if (!scope) {
          scope = {path: '/api/dialogue/canvas/' + projectId, keys: [], turns: new Map(), documents: [], references: new Set(),
            revision: 0, automaticGeneration: new Map(), generationProgress: new Map()};
          controls();
        }
        const current = scope;
        await loadConversation(current);
        if (scope === current && !form.hidden) loadModels();
      },
      hide() { visible = false; schedule(); },
      reset() {
        visible = false;
        clearTimeout(timer);
        scope = null;
        status.textContent = docStatus.textContent = question.value = '';
        packSize.value = 50;
        key.replaceChildren();
        model.replaceChildren();
        docList.replaceChildren();
        docChoices.replaceChildren();
        docForm.hidden = true;
        for (const tool of form.querySelectorAll('.canvas-composer-tool')) tool.open = false;
        answerMarkup.clear();
        renderReferenceCount();
        controls();
      },
      activate() { if (scope?.loaded && !scope.keys.length) loadModels(); },
      refreshModels() { if (visible) return loadModels(); },
      async openDocuments() {
        const current = scope;
        try { await loadDocuments(current); }
        catch (error) { if (scope === current) docStatus.textContent = error.message; }
      },
      earlier: () => scope?.older,
      history(canGenerate, jobs) {
        return [...(scope?.turns.values() || [])].map(turn => {
          const id = esc(turn.id);
          const phase = turn.phase === 'summarizing' ? turn.summary_progress || '正在总结历史…' : '正在回答…';
          const state = turn.status === 'running' ? 'pending' : 'error';
          let generation = '';
          if (turn.generation_plan) {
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
            <small class="canvas-turn-meta" title="${esc(turn.key_name)}"><strong class="canvas-turn-model">${esc(turn.model)}</strong><time>${date(turn.created_at)}</time></small>
            ${generation || (turn.answer ? `<div class="canvas-dialogue-answer">${answer || esc(turn.answer)}</div><div class="canvas-dialogue-turn-actions">
              ${canGenerate ? `<button type="button" class="quiet" data-dialogue-prompt="${id}">用作提示词</button>` : ''}
              <button type="button" class="quiet" data-dialogue-save-document="${id}">保存为文档</button></div>` :
              `<p class="canvas-response-state" data-state="${state}" role="status">${esc(turn.error || phase)}</p>`)}
          </article>`};
        });
      },
      loadOlder,
      startDocument,
      generationRequests,
      submitGeneration: id => scope && runGeneration(scope, scope.turns.get(id)),
      turn: id => scope?.turns.get(id)
    };
  };
})();
