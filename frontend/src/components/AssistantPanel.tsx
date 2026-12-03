import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, PointerEvent } from 'react';
import { ArrowDownLeft, GripVertical, Send, X } from 'lucide-react';
import { api } from '../api/client';
import type { AssistantAction, AssistantArea, AssistantEditor, AssistantReply, RoiSnapshot } from './assistantContext';
import './AssistantPanel.css';

const prompts: Record<AssistantArea, {text:string; action?:AssistantAction}[]> = {
  dashboard: [{text:'Что означает выручка под риском?'}, {text:'За какой период видны начисления?'}],
  queue: [
    {text:'Предложи короткое напоминание', action:'draft'},
    {text:'Сделай тон напоминания нейтральным', action:'draft'},
    {text:'Что значит этот повод для связи?', action:'clinical_reason'},
  ],
  roi: [
    {text:'Что такое ROI?'},
    {text:'Объясни текущий ROI', action:'roi'},
    {text:'Как получилась точка безубыточности?', action:'break_even'},
    {text:'Что изменится при стоимости контакта 80 ₽?', action:'contact_scenario'},
  ],
  upload: [{text:'Почему карточки пропущены?'}, {text:'Где посмотреть ошибки импорта?'}],
};
const labels: Record<AssistantArea, string> = {
  dashboard: 'Показатели', queue: 'Очередь и письма', roi: 'Экономика и ROI', upload: 'Качество данных',
};
type Target = Pick<AssistantEditor, 'key' | 'text' | 'draft'>;
interface Message {
  id: number;
  question: string;
  reply?: AssistantReply;
  target?: Target;
  applied?: boolean;
  failed?: boolean;
}

function answerContent(text: string) {
  return text.replace(/^#{1,4}\s+(.+)$/gm, '**$1**').split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g).map((part,index) => {
    if (part.startsWith('**') && part.endsWith('**')) return <strong key={index}>{part.slice(2,-2)}</strong>;
    if (part.startsWith('`') && part.endsWith('`')) return <code key={index}>{part.slice(1,-1)}</code>;
    return part;
  });
}

interface Position {
  left: number;
  top: number;
}

const EDGE_GAP = 12;
const movement = {
  ArrowLeft: [-1,0], ArrowRight: [1,0], ArrowUp: [0,-1], ArrowDown: [0,1],
} as const;

function keepInViewport(position: Position, panel: HTMLElement): Position {
  const {clientWidth, clientHeight} = document.documentElement;
  const maxLeft = Math.max(EDGE_GAP, clientWidth - panel.offsetWidth - EDGE_GAP);
  const maxTop = Math.max(EDGE_GAP, clientHeight - panel.offsetHeight - EDGE_GAP);
  return {
    left: Math.min(maxLeft, Math.max(EDGE_GAP, position.left)),
    top: Math.min(maxTop, Math.max(EDGE_GAP, position.top)),
  };
}

export function AssistantPanel({open, area, roi, editor, onClose, onApplied}: {
  open: boolean;
  area: AssistantArea;
  roi: RoiSnapshot | null;
  editor: AssistantEditor | null;
  onClose: () => void;
  onApplied: () => void;
}) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [position,setPosition] = useState<Position|null>(null);
  const [moving,setMoving] = useState(false);
  const panel = useRef<HTMLElement>(null);
  const drag = useRef<{id:number; offsetX:number; offsetY:number}|null>(null);
  const inFlight = useRef(false);
  const nextId = useRef(0);
  const field = useRef<HTMLTextAreaElement>(null);
  const log = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open && window.matchMedia('(pointer: fine)').matches) field.current?.focus({preventScroll:true});
  }, [open]);
  useLayoutEffect(() => {
    const element = panel.current;
    if (!open || !element) return;
    function fit() {
      if (!element) return;
      setPosition(previous=>{
        if (!previous) return previous;
        const next = keepInViewport(previous,element);
        return next.left === previous.left && next.top === previous.top ? previous : next;
      });
    }
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(element);
    window.addEventListener('resize',fit);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize',fit);
      drag.current = null;
      setMoving(false);
    };
  }, [open]);
  useEffect(() => {
    if (open && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [open, messages, busy]);

  function startMove(event: PointerEvent<HTMLDivElement>) {
    if (!event.isPrimary || event.button !== 0 || !panel.current) return;
    const rect = panel.current.getBoundingClientRect();
    drag.current = {id:event.pointerId,offsetX:event.clientX - rect.left,offsetY:event.clientY - rect.top};
    event.currentTarget.setPointerCapture(event.pointerId);
    setMoving(true);
  }

  function pointerMove(event: PointerEvent<HTMLDivElement>) {
    if (drag.current?.id !== event.pointerId || !panel.current) return;
    setPosition(keepInViewport({
      left:event.clientX - drag.current.offsetX,
      top:event.clientY - drag.current.offsetY,
    },panel.current));
  }

  function stopMove(event: PointerEvent<HTMLDivElement>) {
    if (drag.current?.id !== event.pointerId) return;
    drag.current = null;
    setMoving(false);
  }

  function keyboardMove(event: KeyboardEvent<HTMLButtonElement>) {
    if (event.key === 'Home') {
      event.preventDefault();
      setPosition(null);
      return;
    }
    const direction = movement[event.key as keyof typeof movement];
    const element = panel.current;
    if (!direction || !element) return;
    event.preventDefault();
    const rect = element.getBoundingClientRect();
    const step = event.shiftKey ? 48 : 16;
    setPosition(keepInViewport({left:rect.left + step * direction[0],top:rect.top + step * direction[1]},element));
  }

  async function send(raw: string, action?: AssistantAction) {
    const value = raw.trim();
    if (!value || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setQuestion(previous => previous.trim() === value ? '' : previous);
    setNotice('');
    const id = ++nextId.current;
    const target = editor ? {key:editor.key, text:editor.text, draft:editor.draft} : undefined;
    setMessages(previous => [...previous.slice(-23), {id, question:value, target}]);
    const history = messages.flatMap(({question,reply}) =>
      reply && !reply.draft ? [{question,answer:reply.answer.slice(0,2400)}] : []
    ).slice(-6);
    try {
      const reply = await api.askAssistant({
        question:value, area, roi:area === 'roi' ? roi : undefined,
        draft:area === 'queue' ? target?.draft : undefined,
        history, action,
      });
      setMessages(previous => previous.map(item => item.id === id ? {...item, reply} : item));
    } catch {
      setMessages(previous => previous.map(item => item.id === id ? {...item, failed:true} : item));
      setQuestion(previous => previous || value);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  function canApply(message: Message) {
    return Boolean(area === 'queue' && message.target && editor &&
      editor.key === message.target.key && editor.text === message.target.text &&
      editor.draft.trigger === message.target.draft.trigger && editor.draft.tone === message.target.draft.tone);
  }

  function apply(message: Message) {
    if (!message.reply?.draft || !canApply(message) || !editor?.apply(message.reply.draft)) {
      setNotice('Не удалось вставить вариант. Проверьте карточку, лимит длины или дождитесь завершения операции.');
      return;
    }
    setMessages(previous => previous.map(item => item.id === message.id ? {...item, applied:true} : item));
    setNotice('Вариант вставлен в редактор.');
    onApplied();
  }

  return <aside ref={panel} id="clinic-assistant" className="assistant-panel" hidden={!open}
    aria-labelledby="assistant-heading" data-moving={moving || undefined}
    style={position ? {...position,right:'auto',bottom:'auto'} : undefined}
    onKeyDown={event=>{if (event.key === 'Escape' && !event.nativeEvent.isComposing) onClose();}}>
    <header className="assistant-header">
      <div className="assistant-move-area" onPointerDown={startMove} onPointerMove={pointerMove}
        onPointerUp={stopMove} onPointerCancel={stopMove} onLostPointerCapture={stopMove}>
        <button className="assistant-grip" type="button" onKeyDown={keyboardMove}
          aria-label="Переместить помощника" aria-describedby="assistant-move-help"
          title="Перетащите окно или используйте стрелки">
          <GripVertical size={19} aria-hidden="true"/>
        </button>
        <span id="assistant-move-help" className="sr-only">Стрелки перемещают окно. Home возвращает в правый нижний угол.</span>
        <div>
          <h2 id="assistant-heading">Помощник</h2>
          <p>{labels[area]}</p>
        </div>
      </div>
      <button className="assistant-close" type="button" onClick={onClose} aria-label="Закрыть помощника">
        <X size={20} aria-hidden="true"/>
      </button>
    </header>

    <div ref={log} className="assistant-log" role="log" aria-label="Диалог с помощником" aria-live="polite">
      {!messages.length && <p className="assistant-empty">Задайте вопрос своими словами. Можно уточнять ответ или попросить пример.</p>}
      {messages.map(message => <div className="assistant-turn" key={message.id}>
        <p className="assistant-user">{message.question}</p>
        {message.reply && <div className="assistant-answer">
          <p>{answerContent(message.reply.answer)}</p>
          {message.reply.source === 'gigachat' && !message.reply.draft && <small>GigaChat</small>}
          {message.reply.draft && <>
            <small>{message.reply.source === 'gigachat' ? 'Вариант GigaChat' : 'Шаблон клиники'}</small>
            <blockquote>{message.reply.draft}</blockquote>
            {message.applied ? <small>Вставлено в редактор</small> : canApply(message) ?
              <button type="button" className="assistant-apply" onClick={()=>apply(message)}>
                <ArrowDownLeft size={15} aria-hidden="true"/>Вставить в редактор
              </button> : <small>Карточка, текст или тон изменились. Запросите новый вариант.</small>}
          </>}
        </div>}
        {message.failed && <p className="assistant-error">Связь с помощником прервалась. Можно отправить вопрос ещё раз.</p>}
      </div>)}
      {busy && <p className="assistant-empty" role="status">Готовлю ответ…</p>}
    </div>

    <div className="assistant-input-area">
      {notice && <p className="assistant-notice" role="status">{notice}</p>}
      <div className="assistant-prompts" aria-label="Примеры вопросов">
        {prompts[area].map(({text,action}) =>
          <button key={text} type="button" onClick={()=>void send(text,action)} disabled={busy}>{text}</button>)}
      </div>
      <form className="assistant-form" onSubmit={event=>{event.preventDefault(); void send(question);}}>
        <textarea ref={field} rows={2} maxLength={500} aria-label="Вопрос помощнику" placeholder="Напишите вопрос"
          value={question} onChange={event=>setQuestion(event.target.value)} onKeyDown={event=>{
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              void send(question);
            }
          }}/>
        <button type="submit" className="assistant-send" aria-label="Отправить вопрос" disabled={busy || !question.trim()}>
          <Send size={17} aria-hidden="true"/>
        </button>
      </form>
      <div className="assistant-footer">
        <small>Вопросы обрабатывает GigaChat. Не вводите личные данные пациентов.</small>
        {!!messages.length && <button type="button" onClick={()=>{setMessages([]);setNotice('');}} disabled={busy}>Очистить чат</button>}
      </div>
    </div>
  </aside>;
}
