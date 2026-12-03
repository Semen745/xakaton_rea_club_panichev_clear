import { useLayoutEffect, useRef, useState } from 'react';
import { ChartNoAxesCombined, Layers3, MessagesSquare, Calculator, MessageCircle } from 'lucide-react';
import { AssistantPanel } from './components/AssistantPanel';
import type { AssistantEditor, RoiSnapshot } from './components/assistantContext';
import { ClinicSettings } from './components/CommunicationDesk';
import { Executive } from './pages/Executive';
import { QueueAndLetters } from './pages/QueueAndLetters';
import { UploadMonitor } from './pages/UploadMonitor';
import { RoiCalculator } from './pages/RoiCalculator';
import { PatientPreview } from './pages/PatientPreview';
import type { Journey, ServiceTransition } from './api/types';

const tabs = [
  { id: 'dashboard', label: 'Показатели', icon: ChartNoAxesCombined },
  { id: 'queue', label: 'Очередь и письма', icon: MessagesSquare },
  { id: 'roi', label: 'Экономика и ROI', icon: Calculator },
] as const;
type Tab = typeof tabs[number]['id'] | 'upload';
const tabHashes: Record<string, Tab> = { '#roi': 'roi', '#queue': 'queue', '#upload': 'upload' };

export default function App() {
  const [tab, setTab] = useState<Tab>(() => tabHashes[window.location.hash] ?? 'dashboard');
  const [assistantOpen,setAssistantOpen] = useState(false);
  const [roiSnapshot,setRoiSnapshot] = useState<RoiSnapshot|null>(null);
  const [assistantEditor,setAssistantEditor] = useState<AssistantEditor|null>(null);
  const assistantToggle = useRef<HTMLButtonElement>(null);
  const [openedUpload, setOpenedUpload] = useState(tab === 'upload');
  const [openedQueue, setOpenedQueue] = useState(tab === 'queue');
  const [openedEconomics, setOpenedEconomics] = useState(tab === 'roi');
  const [segment, setSegment] = useState('');
  const [previewId, setPreviewId] = useState<number | null>(null);
  const [journey, setJourney] = useState<Journey>();
  const [draftsRequest, setDraftsRequest] = useState(0);
  const [month, setMonth] = useState('');
  const letterEdits = useRef(new Map<number, string>());
  const scrollByTab = useRef<Partial<Record<Tab, number>>>({});
  useLayoutEffect(() => { window.scrollTo(0, scrollByTab.current[tab] ?? 0); }, [tab, previewId]);
  const nav = useRef<HTMLElement>(null);
  const indicator = useRef<HTMLSpanElement>(null);

  useLayoutEffect(() => {
    const menu = nav.current;
    const highlight = indicator.current;
    if (!menu || !highlight) return;
    const active = menu.querySelector<HTMLButtonElement>('[aria-current="page"]');
    if (!active) return;

    const align = () => {
      highlight.style.width = `${active.offsetWidth}px`;
      highlight.style.height = `${active.offsetHeight}px`;
      highlight.style.transform = `translate(${active.offsetLeft}px, ${active.offsetTop}px)`;
    };
    align();
    const observer = new ResizeObserver(align);
    observer.observe(menu);
    menu.querySelectorAll('button').forEach(button => observer.observe(button));
    return () => observer.disconnect();
  }, [tab]);

  const [transition, setTransition] = useState<ServiceTransition>();
  function openAssistant() {
    setAssistantOpen(true);
  }
  function closeAssistant(restoreFocus=true) {
    setAssistantOpen(false);
    if (restoreFocus) requestAnimationFrame(()=>assistantToggle.current?.focus({preventScroll:true}));
  }
  function navigate(next: Tab, filter?: string, route?: Journey, link?: ServiceTransition) {
    if (next !== tab && nav.current) nav.current.dataset.animate = 'true';
    if (next !== tab) scrollByTab.current[tab] = window.scrollY;
    if (filter !== undefined) {
      setSegment(filter);
      setJourney(route);
      setTransition(link);
    }
    if (next === 'queue') setOpenedQueue(true);
    if (next === 'upload') setOpenedUpload(true);
    if (next === 'roi') setOpenedEconomics(true);
    if (next !== 'dashboard' || window.location.hash in tabHashes) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search + (next === 'dashboard' ? '' : '#' + next));
    }
    setTab(next);

  }

  return <>
  <div className="clinic-shell" hidden={previewId !== null}>
    <header className="clinic-header">
      <div className="brand"><span className="ilfa-mark" aria-label="Ильфа">IL<span>F</span>A</span></div>
      <nav ref={nav} className="clinic-nav" aria-label="Разделы приложения">
        <span ref={indicator} className="clinic-nav-indicator" hidden={tab === 'upload'} aria-hidden="true" />
        {tabs.map(({ id, label, icon: Icon }) => <button type="button" key={id} aria-current={tab === id ? 'page' : undefined}
          onClick={() => navigate(id)}><Icon size={16} aria-hidden="true" />{label}</button>)}
      </nav>
      <div className="clinic-header-actions">
        <button type="button" ref={assistantToggle} className="assistant-toggle" aria-label="Помощник"
          aria-expanded={assistantOpen} aria-controls="clinic-assistant"
          onClick={()=>assistantOpen ? closeAssistant() : openAssistant()}>
          <MessageCircle size={17} aria-hidden="true"/><span>Помощник</span>
        </button>
        <ClinicSettings />
        <button type="button" className="data-quality-open" aria-label="Качество данных" title="Качество данных"
          aria-current={tab === 'upload' ? 'page' : undefined} onClick={() => navigate('upload')}>
          <Layers3 size={18} aria-hidden="true" />
        </button>
      </div>
    </header>
    <main className="clinic-main">
      <div className="clinic-panel-entry" hidden={tab !== 'dashboard'}>
        <Executive month={month} setMonth={setMonth} onDrafts={() => {navigate('queue', ''); setDraftsRequest(request => request + 1);}} onUpload={() => navigate('upload')} onSegment={s => navigate('queue', s)} onJourney={j => navigate('queue', '', j)}
          onTransition={link => navigate('queue', '', undefined, link)} />
      </div>
        {openedQueue && <div hidden={tab !== 'queue'}><QueueAndLetters onAssistantEditor={setAssistantEditor} openAssistant={openAssistant} edits={letterEdits.current} draftsRequest={draftsRequest} journey={journey}
          transition={transition} segment={segment} clearSegment={() => navigate('queue', '')} onPreview={id => {scrollByTab.current[tab] = window.scrollY;setPreviewId(id);}} /></div>}
        {openedUpload && <div hidden={tab !== 'upload'}><UploadMonitor /></div>}
      {openedEconomics && <div hidden={tab !== 'roi'}><RoiCalculator onAssistantRoi={setRoiSnapshot} /></div>}
    </main>
    <AssistantPanel open={assistantOpen} area={tab} roi={roiSnapshot} editor={tab === 'queue' ? assistantEditor : null}
      onClose={()=>closeAssistant()} onApplied={()=>closeAssistant(false)} />
  </div>
  {previewId !== null && <PatientPreview patientId={previewId} onBack={() => setPreviewId(null)} />}
  </>;
}
