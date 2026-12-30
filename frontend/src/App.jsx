import React, { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Activity, AlertTriangle, Bot, CheckCircle, ChevronRight, ClipboardList,
  Clock3, FileCheck2, LayoutDashboard, LogOut, Menu, MessageSquare,
  Search, ShieldCheck, UserRound, X
} from "lucide-react";
import { api, clearSession, downloadAttachment, saveSession } from "./api";

const officerNav = [
  ["overview", "Command Overview", LayoutDashboard],
  ["grievances", "Grievance Management", ClipboardList],
  ["agents", "AI Agent Intelligence", Bot],
  ["evidence", "Evidence Verification", FileCheck2],
  ["duplicates", "Duplicate Detection", Search],
  ["sla", "SLA & Escalation Monitor", Clock3],
  ["performance", "Department Performance", Activity],
  ["policy", "Policy Management", ShieldCheck],
  ["audit", "Audit & Activity History", ClipboardList],
];

function Login({ onRole }) {
  const navigate = useNavigate();
  const [mode, setMode] = useState("citizen");
  const [signup, setSignup] = useState(false);
  const [officer, setOfficer] = useState(false);
  const [form, setForm] = useState({ name: "", email: "", phone: "", password: "" });
  const [error, setError] = useState("");
  const [loading, setLoading] = useLoading();
  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const path = officer ? "/auth/officer/login" : signup ? "/auth/register" : "/auth/login";
      const data = await api(path, { method: "POST", body: JSON.stringify(form) });
      saveSession(data, officer ? "officer" : "citizen");
      onRole(officer ? "officer" : "citizen");
      navigate(officer ? "/officer" : "/citizen");
    } catch (err) {
      setError(officer ? (err.message === "Invalid email or password." ? "Invalid officer email or password." : err.message) : err.message);
    } finally {
      setLoading(false);
    }
  };
  return (
    <div className="login-page">
      <button className="officer-link" onClick={() => setOfficer(!officer)}>{officer ? "Citizen Login" : "Officer Login"} <ChevronRight size={16}/></button>
      <div className="login-brand"><div className="emblem">JS</div><div><b>JANSEVA AI</b><span>Intelligent Grievance Redressal Command Centre</span></div></div>
      <div className="login-card">
        <div className="login-icon">{officer ? <ShieldCheck/> : <UserRound/>}</div>
        <h1>{officer ? "Officer Command Centre" : signup ? "Create Citizen Account" : "Citizen Sign In"}</h1>
        <p>{officer ? "Secure officer authentication" : signup ? "Register to submit and track grievances" : "Sign in to register and track your grievances"}</p>
        {error && <div className="alert error">{error}</div>}
        <form onSubmit={submit}>
          {signup && !officer && <label>Full name<input required value={form.name} onChange={e=>setForm({...form,name:e.target.value})}/></label>}
          <label>{officer ? "Officer email" : "Email address"}<input type="email" required value={form.email} onChange={e=>setForm({...form,email:e.target.value})}/></label>
          {signup && !officer && <label>Phone<input value={form.phone} onChange={e=>setForm({...form,phone:e.target.value})}/></label>}
          <label>Password<input type="password" minLength={8} required value={form.password} onChange={e=>setForm({...form,password:e.target.value})}/></label>
          <button className="primary" disabled={loading}>{loading ? "Please wait…" : officer ? "Officer Sign In" : signup ? "Create Account" : "Sign In"}</button>
        </form>
        {!officer && <div className="signup">{signup ? "Already registered?" : "New citizen?"} <button onClick={()=>setSignup(!signup)}>{signup ? "Sign In" : "Sign Up"}</button></div>}
      </div>
      <div className="login-footer">Secure · Multilingual · Policy-driven · Citizen owned</div>
    </div>
  );
}

function useLoading(){ return useState(false); }

function CitizenDashboard({ onLogout }) {
  const [tab,setTab]=useState("register");
  const [grievances,setGrievances]=useState([]);
  const [loading,setLoading]=useState(true);
  const [newRequest,setNewRequest]=useState(0);
  const refreshGrievances=()=>{setLoading(true);api("/grievances/my").then(setGrievances).catch(()=>setGrievances([])).finally(()=>setLoading(false));};
  useEffect(()=>{refreshGrievances();},[]);
  const counts=useMemo(()=>grievances.reduce((a,g)=>{a[g.status]=(a[g.status]||0)+1;return a;},{}),[grievances]);
  return <div className="app-shell citizen-shell">
    <aside className="sidebar citizen-side"><div className="side-brand">JANSEVA <b>AI</b></div><nav>
      <button className={tab==="overview"?"active":""} onClick={()=>setTab("overview")}><LayoutDashboard/>Overview</button>
      <button className={tab==="register"?"active":""} onClick={()=>{setTab("register");setNewRequest(n=>n+1);}}><MessageSquare/>Register Grievance</button>
      <button className={tab==="track"?"active":""} onClick={()=>{setTab("track");refreshGrievances();}}><ClipboardList/>Track My Complaints</button>
    </nav><button className="logout" onClick={onLogout}><LogOut/>Logout</button></aside>
    <main><Topbar title={tab==="overview"?"Citizen Dashboard":tab==="register"?"AI Complaint Registration":"Track My Complaints"} user={localStorage.getItem("janseva_name")}/>
      {tab==="overview"&&<div className="content"><h1>Welcome to JANSEVA AI</h1><p className="muted">Register, understand and track your grievance securely.</p>
        <div className="kpi-grid"><Kpi label="Total Complaints" value={grievances.length}/><Kpi label="Submitted" value={counts.Submitted||0}/><Kpi label="In Progress" value={counts["In Progress"]||0}/><Kpi label="Resolved" value={counts.Resolved||0}/></div>
        <div className="action-grid"><button className="action-card" onClick={()=>{setTab("register");setNewRequest(n=>n+1);}}><MessageSquare/><h3>Register New Grievance</h3><p>Describe your complaint naturally in English, Hindi or Marathi.</p></button><button className="action-card" onClick={()=>setTab("track")}><ClipboardList/><h3>Track My Complaints</h3><p>View only your own grievance records and status.</p></button></div>
      </div>}
      <div hidden={tab!=="register"}><IntakeChat onSubmitted={refreshGrievances} newRequest={newRequest}/></div>
      {tab==="track"&&<Track grievances={grievances} loading={loading}/>}
    </main>
  </div>;
}

function Topbar({title,user}){return <header className="topbar"><div><b>{title}</b></div><div className="profile"><UserRound/> <span>{user||"Citizen"}</span></div></header>}

function Kpi({label,value,color}){return <div className={`kpi ${color||""}`}><span>{label}</span><b>{value}</b></div>}

function IntakeChat({onSubmitted,newRequest}) {
  const [session,setSession]=useState(null);
  const [messages,setMessages]=useState([]);
  const [input,setInput]=useState("");
  const [state,setState]=useState({});
  const [loading,setLoading]=useState(false);
  const [language,setLanguage]=useState("en");
  const [editMode,setEditMode]=useState(false);
  const [editOriginal,setEditOriginal]=useState("");
  const [editLocation,setEditLocation]=useState("");
  const [editAnswers,setEditAnswers]=useState("{}");
  const [micState,setMicState]=useState("idle");
  const [micError,setMicError]=useState("");
  const recognitionRef=useRef(null);
  const baseInputRef=useRef("");
  const fileInputRef=useRef(null);
  const [attachments,setAttachments]=useState([]);
  const [uploading,setUploading]=useState(false);
  const [uploadError,setUploadError]=useState("");
  const startNewSession=async()=>{
    sessionStorage.removeItem("janseva_intake_session");
    setSession(null);setMessages([]);setState({});setAttachments([]);setInput("");setEditMode(false);
    try{
      const d=await api("/intake/session",{method:"POST",body:JSON.stringify({language})});
      setSession(d.session_id);sessionStorage.setItem("janseva_intake_session",d.session_id);
      setMessages(d.conversation?.length?d.conversation.map(x=>({role:x.role,text:x.text})):[{role:"agent",text:d.reply}]);
      setState(d.state);setAttachments(d.attachments||[]);
    }catch(e){setMessages([{role:"agent",text:e.message}]);}
  };
  useEffect(()=>{
    const saved=sessionStorage.getItem("janseva_intake_session");
    const load=saved?api(`/intake/session/${saved}`):api("/intake/session",{method:"POST",body:JSON.stringify({language})});
    load.then(d=>{
      if(d.grievance_id || d.phase==="submitted"){
        sessionStorage.removeItem("janseva_intake_session");
        startNewSession();
        return;
      }
      setSession(d.session_id);sessionStorage.setItem("janseva_intake_session",d.session_id);
      setMessages(d.conversation?.length?d.conversation.map(x=>({role:x.role,text:x.text})):[{role:"agent",text:d.reply}]);
      setState(d.state);setAttachments(d.attachments||[]);
    }).catch(e=>setMessages([{role:"agent",text:e.message}]));
  },[]);
  useEffect(()=>{if(newRequest>0)startNewSession();},[newRequest]);
  const send=async(e)=>{e.preventDefault();if(!input.trim()||loading)return;const text=input;setInput("");setMessages(m=>[...m,{role:"citizen",text}]);setLoading(true);try{const d=await api(`/intake/session/${session}/message`,{method:"POST",body:JSON.stringify({message:text})});setMessages(m=>[...m,{role:"agent",text:d.reply}]);setState(d.state);}catch(err){setMessages(m=>[...m,{role:"agent",text:err.message}]);}finally{setLoading(false);}};
  const confirmAndSubmit=async()=>{try{const d=await api(`/intake/session/${session}/confirm-and-submit`,{method:"POST",body:"{}"});setState(d.state);setMessages(d.conversation?.length?d.conversation.map(x=>({role:x.role,text:x.text})):[...messages,{role:"agent",text:d.reply}]);if(d.grievance_id){onSubmitted?.();sessionStorage.removeItem("janseva_intake_session");}}catch(e){setMessages(m=>[...m,{role:"agent",text:e.message}]);}};
  const changeLanguage=async(e)=>{const next=e.target.value;setLanguage(next);if(session){try{await api(`/intake/session/${session}/language`,{method:"POST",body:JSON.stringify({language:next})});}catch(err){setMicError(err.message);}}};
  const startVoice=()=>{
    const SpeechRecognition=window.SpeechRecognition||window.webkitSpeechRecognition;
    if(!SpeechRecognition){setMicError("Speech recognition is not supported in this browser. Use Chrome or Edge, or continue typing.");setMicState("idle");return;}
    setMicError("");
    baseInputRef.current=input;
    const recognition=new SpeechRecognition();
    recognition.lang={en:"en-IN",hi:"hi-IN",mr:"mr-IN"}[language];
    recognition.interimResults=true;
    recognition.continuous=false;
    recognition.onstart=()=>setMicState("recording");
    recognition.onresult=(event)=>{
      let interim="";
      let final="";
      for(let i=event.resultIndex;i<event.results.length;i++){
        const text=event.results[i][0].transcript;
        if(event.results[i].isFinal) final+=text;
        else interim+=text;
      }
      if(final){setInput(baseInputRef.current+(baseInputRef.current?" ":"")+final.trim());setMicState("processing");}
      else setInput(baseInputRef.current+(baseInputRef.current?" ":"")+interim);
    };
    recognition.onerror=(event)=>{
      const messages={not_allowed:"Microphone permission was denied. Allow microphone access or continue typing.",no_speech:"No speech was detected. Try again.",audio_capture:"No microphone was found.",network:"Speech recognition network error. Continue typing or try again."};
      setMicError(messages[event.error]||`Speech recognition error: ${event.error}`);
      setMicState("idle");
    };
    recognition.onend=()=>setMicState("idle");
    recognitionRef.current=recognition;
    try{recognition.start();}catch{setMicError("Recording could not start. Try again or continue typing.");setMicState("idle");}
  };
  const stopVoice=()=>{if(recognitionRef.current){recognitionRef.current.stop();setMicState("processing");}};
  const uploadFiles=async(e)=>{
    const files=Array.from(e.target.files||[]);
    if(!files.length||!session)return;
    setUploadError("");setUploading(true);
    const form=new FormData();
    files.forEach(file=>form.append("files",file));
    try{const d=await api(`/intake/session/${session}/attachments`,{method:"POST",body:form});setAttachments(d.session_attachments||[]);setState(s=>({...s,attachments:d.session_attachments||[]}));setMessages(m=>[...m,{role:"agent",text:`${files.length} attachment(s) uploaded successfully.`}]);}
    catch(err){setUploadError(err.message);}
    finally{setUploading(false);e.target.value="";}
  };
  const openEdit=()=>{setEditOriginal(state.summary?.original_complaint||"");setEditLocation(state.summary?.location||"");setEditAnswers(JSON.stringify(state.summary?.answers||{},null,2));setEditMode(true);}
  const saveEdit=async()=>{try{const answers=JSON.parse(editAnswers);const d=await api(`/intake/session/${session}/edit`,{method:"POST",body:JSON.stringify({updates:{original_complaint:editOriginal,location:editLocation,answers}})});setState(d.state);setEditMode(false);setMessages(m=>[...m,{role:"agent",text:d.reply}]);}catch(e){setMessages(m=>[...m,{role:"agent",text:e.message}]);}};
  const summary=state.summary;
  const extracted=state.extracted||{};
  const locationDetails=extracted.location_details||{};
  const answers=state.answers||extracted.answers||{};
  const missing=state.missing_fields||[];
  return <div className="content chat-layout"><div className="chat-panel"><div className="chat-head"><Bot/> AI Intake & Understanding <select value={language} onChange={changeLanguage}><option value="en">English</option><option value="hi">हिन्दी</option><option value="mr">मराठी</option></select><button type="button" className="new-complaint" onClick={startNewSession}>New Complaint</button></div><div className="messages">{messages.map((m,i)=><div key={i} className={`bubble ${m.role}`}>{m.text}</div>)}{loading&&<div className="bubble agent">Understanding…</div>}</div>{micError&&<div className="mic-error">{micError}</div>}<div className="mic-state">{micState==="recording"?"Recording…":micState==="processing"?"Processing speech…":""}</div><form className="chat-input" onSubmit={send}><input value={input} onChange={e=>setInput(e.target.value)} placeholder="Describe your complaint naturally…"/><button type="button" className={`mic ${micState==="recording"?"recording":""}`} onClick={micState==="recording"?stopVoice:startVoice} aria-label={micState==="recording"?"Stop recording":"Start voice input"}>{micState==="recording"?"Stop":"Mic"}</button><button type="button" className="attach" onClick={()=>fileInputRef.current?.click()} disabled={uploading}>{uploading?"Uploading…":"Attach"}</button><input ref={fileInputRef} type="file" hidden multiple accept="image/*,audio/*,video/*" onChange={uploadFiles}/><button>Send</button></form>{uploadError&&<div className="mic-error">{uploadError}</div>}<div className="attachment-list">{attachments.map(a=><span key={a.id}>{a.kind}: {a.original_name}</span>)}</div></div>
    <div className="summary-panel"><h3>Extracted Complaint Details</h3>{extracted.complaint_description||summary?<div><div className="detail-grid"><Detail label="Original complaint" value={summary?.original_complaint||extracted.complaint_description}/><Detail label="Category" value={summary?.category||extracted.category}/><Detail label="Subcategory" value={summary?.subcategory||extracted.subcategory}/><Detail label="Street" value={locationDetails.street}/><Detail label="Area" value={locationDetails.area}/><Detail label="District" value={locationDetails.district}/><Detail label="Taluka" value={locationDetails.taluka}/><Detail label="Landmark" value={locationDetails.landmark||answers.landmark}/><Detail label="Duration" value={summary?.problem_duration||extracted.problem_duration}/><Detail label="Impact" value={summary?.impact||answers.impact}/><Detail label="Urgency" value={extracted.urgency_indicators?.join(", ")}/><Detail label="Policy" value={summary?.policy_version||state.policy_version}/></div>{Object.keys(answers).length>0&&<div className="answers-grid"><h4>Policy-required answers</h4>{Object.entries(answers).map(([key,value])=><Detail key={key} label={key.replaceAll("_"," ")} value={typeof value==="boolean"?value?"Yes":"No":String(value)}/>)}</div>}<div className={`missing-state ${missing.length?"missing":"complete"}`}>{missing.length?`Missing: ${missing.join(", ")}`:"Required information complete"}</div>{summary&&<div>{editMode?<div className="edit-panel"><label>Complaint<textarea value={editOriginal} onChange={e=>setEditOriginal(e.target.value)}/></label><label>Location<input value={editLocation} onChange={e=>setEditLocation(e.target.value)}/></label><label>Answers JSON<textarea value={editAnswers} onChange={e=>setEditAnswers(e.target.value)}/></label><button className="primary" onClick={saveEdit}>Save Corrections</button></div>:<><button className="secondary" onClick={openEdit}>Edit Complaint</button>{state.citizen_confirmation_status==="pending"&&<button className="primary" onClick={confirmAndSubmit}>Confirm & Submit Complaint</button>}</>}</div>}</div>:<div className="empty">Details will appear as the conversation progresses.</div>}<div className="handoff"><b>Handoff:</b> {state.handoff_status||"not_ready"}</div>{state.grievance_id&&<div className="success"><CheckCircle/> Complaint submitted successfully. Grievance ID: <b>{state.grievance_id}</b>{state.agent2_decision&&<div className="decision-summary"><DecisionBadge decision={state.agent2_decision.decision}/><div>{state.agent2_decision.human_review_required?"Human review required":state.agent2_decision.automated_processing_eligible?"Auto-processing eligible — not resolved or closed":"Policy review required"}</div><div>Readiness: {state.agent2_decision.readiness_score}/100</div><div>Auto-close: {state.agent2_decision.auto_close_allowed?"Allowed":"Not allowed"}</div></div>}</div>}</div></div>
}

function Detail({label,value}){return <div className="detail-item"><span>{label}</span><b>{value||"Not provided"}</b></div>}

function EvidenceLink({attachment}) {
  const [error,setError]=useState("");
  const open=async()=>{
    setError("");
    try{
      const blob=await downloadAttachment(attachment.id);
      const url=URL.createObjectURL(blob);
      window.open(url,"_blank","noopener,noreferrer");
      setTimeout(()=>URL.revokeObjectURL(url),30000);
    }catch(e){setError(e.message);}
  };
  return <div><button type="button" className="evidence-link" onClick={open}>{attachment.kind}: {attachment.original_name}</button>{error&&<span className="evidence-error">{error}</span>}</div>;
}

function Track({grievances,loading}){return <div className="content"><h1>Track My Complaints</h1>{loading?<div className="empty">Loading…</div>:!grievances.length?<div className="empty">No complaints submitted by your account.</div>:<div className="table-wrap"><table><thead><tr><th>Grievance ID</th><th>Summary</th><th>Category</th><th>Submission Date</th><th>Department</th><th>Status</th><th>Due Date</th><th>Evidence</th><th>Agent 2 Decision</th></tr></thead><tbody>{grievances.map(g=><tr key={g.id}><td>{g.grievance_id}</td><td>{g.original_complaint.slice(0,80)}</td><td>{g.category||"Unavailable"}</td><td>{new Date(g.created_at).toLocaleDateString()}</td><td>{g.department||"Unavailable"}</td><td><span className={`status ${g.status.toLowerCase().replaceAll(" ","-")}`}>{g.status}</span></td><td>{g.due_date?new Date(g.due_date).toLocaleDateString(): "Unavailable"}</td><td>{g.attachments?.length?<div className="evidence-links">{g.attachments.map(a=><EvidenceLink key={a.id} attachment={a}/>)}</div>:<span>No evidence</span>}</td><td>{g.decision?.decision||"Unavailable"}</td></tr>)}</tbody></table></div>}</div>}

function OfficerDashboard({onLogout}) {
  const [tab,setTab]=useState("overview");
  const [mobile,setMobile]=useState(false);
  return <div className="app-shell officer-shell"><aside className={`sidebar officer-side ${mobile?"open":""}`}><div className="side-brand">JANSEVA <b>COMMAND</b></div><nav>{officerNav.map(([id,label,Icon])=><button key={id} className={tab===id?"active":""} onClick={()=>{setTab(id);setMobile(false)}}><Icon/> {label}</button>)}</nav><div className="officer-profile"><UserRound/><div><b>{localStorage.getItem("janseva_name")||"Officer"}</b><span>Officer account</span></div></div><button className="logout" onClick={onLogout}><LogOut/>Logout</button></aside>
    <main><Topbar title={officerNav.find(x=>x[0]===tab)?.[1]} user={localStorage.getItem("janseva_name")}/><button className="menu" onClick={()=>setMobile(!mobile)}><Menu/></button>{tab==="overview"&&<CommandOverview/>}{tab==="grievances"&&<GrievanceManagement/>}{tab==="agents"&&<AgentIntelligence/>}{!["overview","grievances","agents"].includes(tab)&&<Unavailable title={officerNav.find(x=>x[0]===tab)?.[1]}/>}</main>
  </div>
}

function CommandOverview(){
  const [data,setData]=useState(null);const [error,setError]=useState("");
  useEffect(()=>{api("/analytics/overview").then(setData).catch(e=>setError(e.message));},[]);
  if(error)return <div className="content alert error">{error}</div>;if(!data)return <div className="content empty">Loading real-data analytics…</div>;
  const k=data.kpis;
  return <div className="content"><h1>Command Overview</h1><div className="kpi-grid six"><Kpi label="Total Grievances" value={k.total}/><Kpi label="Pending" value={k.pending}/><Kpi label="In Progress" value={k.in_progress}/><Kpi label="Resolved" value={k.resolved} color="green"/><Kpi label="Overdue" value={k.overdue} color="red"/><Kpi label="At Risk" value={k.at_risk} color="amber"/><Kpi label="Human Review" value={k.human_review_required}/></div>
    <div className="analytics-grid"><Chart title="Daily Submission Trend" rows={data.daily_trend} label="date"/><Chart title="Department Distribution" rows={data.department_distribution} label="name"/><Chart title="Category Distribution" rows={data.category_distribution} label="name"/><Chart title="Status Distribution" rows={data.status_distribution} label="name"/></div>
    <div className="two-col"><div className="panel"><h3>Recent Activity</h3>{data.recent_activity.map((x,i)=><div className="list-row" key={i}><b>{x.grievance_id}</b><span>{x.status}</span></div>)}</div><div className="panel"><h3>Priority Review Queue</h3>{data.priority_queue.map((x,i)=><div className="list-row" key={i}><b>{x.grievance_id}</b><span>{x.category||"Unavailable"}</span></div>)}</div></div>
  </div>
}

function Chart({title,rows,label}){return <div className="panel chart"><h3>{title}</h3>{rows.length?rows.slice(0,12).map((r,i)=><div className="bar-row" key={i}><span>{r[label]}</span><div><i style={{width:`${Math.max(5,(r.count/Math.max(...rows.map(x=>x.count)))*100)}%`}}></i></div><b>{r.count}</b></div>):<div className="empty">No data available.</div>}</div>}

function GrievanceManagement(){
  const [data,setData]=useState({items:[],total:0});const [search,setSearch]=useState("");const [status,setStatus]=useState("");const [page,setPage]=useState(1);const [selected,setSelected]=useState(null);
  const [decision,setDecision]=useState(null);
  const [similarCases,setSimilarCases]=useState(null);
  const [similarError,setSimilarError]=useState("");
  const load=()=>api(`/grievances?search=${encodeURIComponent(search)}&status=${status}&page=${page}`).then(setData).catch(()=>setData({items:[],total:0}));
  useEffect(()=>{load()},[page,status]);
  useEffect(()=>{if(!selected){setDecision(null);return;}api(`/agent2/decision/${selected.grievance_id}`).then(setDecision).catch(()=>setDecision(selected.decision||null));},[selected]);
  useEffect(()=>{
    if(!selected){setSimilarCases(null);setSimilarError("");return;}
    setSimilarCases(null);setSimilarError("");
    api(`/agent3/evidence/${selected.grievance_id}`)
      .then(d=>setSimilarCases(d.case_memory))
      .catch(e=>setSimilarError(e.message));
  },[selected]);
  const update=async(s)=>{await api(`/grievances/${selected.grievance_id}/status`,{method:"PATCH",body:JSON.stringify({status:s})});setSelected(null);load();}
  return <div className="content"><h1>Grievance Management</h1><div className="filters"><div className="search"><Search/><input value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search ID or description"/><button onClick={()=>{setPage(1);load()}}>Search</button></div><select value={status} onChange={e=>setStatus(e.target.value)}><option value="">All statuses</option><option>Submitted</option><option>In Progress</option><option>Resolved</option><option>Escalated</option></select></div>
    <div className="table-wrap"><table><thead><tr><th>ID</th><th>Description</th><th>Category</th><th>Location</th><th>Department</th><th>Submitted</th><th>SLA</th><th>Status</th><th>Action</th></tr></thead><tbody>{data.items.map(g=><tr key={g.id}><td>{g.grievance_id}</td><td>{g.original_complaint.slice(0,60)}</td><td>{g.category||"Unavailable"}</td><td>{g.location||"Unavailable"}</td><td>{g.department||"Unavailable"}</td><td>{new Date(g.created_at).toLocaleDateString()}</td><td>{g.due_date?new Date(g.due_date).toLocaleDateString(): "Unavailable"}</td><td><span className="status">{g.status}</span></td><td><button onClick={()=>setSelected(g)}>View</button></td></tr>)}</tbody></table></div>
    {selected&&<div className="drawer"><button className="close" onClick={()=>setSelected(null)}><X/></button><h2>{selected.grievance_id}</h2><p>{selected.original_complaint}</p><dl><dt>Category</dt><dd>{selected.category}</dd><dt>Location</dt><dd>{selected.location||"Unavailable"}</dd><dt>Department</dt><dd>{selected.department||"Unavailable"}</dd><dt>Due date</dt><dd>{selected.due_date?new Date(selected.due_date).toLocaleString(): "Unavailable"}</dd><dt>Policy</dt><dd>{selected.policy_version}</dd><dt>Handoff</dt><dd>{selected.handoff?.status||"Unavailable"}</dd></dl><h3>Agent 2 Decision</h3>{decision?<div className="decision-panel"><DecisionBadge decision={decision.decision}/><div><b>Human review:</b> {decision.human_review_required?"Required":"Not required"}</div><div><b>Auto-processing:</b> {decision.automated_processing_eligible?"Eligible":"Not eligible"}</div><div><b>Auto-close:</b> {decision.auto_close_allowed?"Allowed":"Not allowed"}</div><div><b>Readiness score:</b> {decision.readiness_score}/100</div><div><b>Confidence calibrated:</b> {decision.confidence_calibrated?"Yes":"No"}</div><div><b>Required fields complete:</b> {decision.required_fields_complete?"Yes":"No"}</div><div><b>Field validation passed:</b> {decision.field_validation_passed?"Yes":"No"}</div><div><b>Unresolved ambiguity:</b> {decision.unresolved_ambiguity?"Yes":"No"}</div><div><b>Sensitive:</b> {decision.sensitive===null?"Unknown":decision.sensitive?"Yes":"No"}</div><div><b>Identity hiding:</b> {decision.identity_hiding===null?"Unknown":decision.identity_hiding?"Yes":"No"}</div><div><b>Auto-resolution allowed:</b> {decision.auto_resolution_allowed===null?"Unknown":decision.auto_resolution_allowed?"Yes":"No"}</div><div><b>Reason codes:</b> {decision.reason_codes?.join(", ")||"None"}</div></div>:<div className="empty">Agent 2 decision unavailable.</div>}<h3>Similar Historical Cases</h3>{similarError?<div className="alert error">{similarError}</div>:!similarCases?<div className="empty">Loading historical evidence…</div>:similarCases.status==="success"?<div className="similar-cases">{similarCases.evidence.map((c,i)=><div className="similar-case" key={c.case_id||i}><div className="similar-case-head"><b>{c.case_id}</b><span>{c.category||"Category unavailable"}</span></div><p>{c.complaint}</p><div><b>Status:</b> {c.status||"Unknown"}</div><div><b>Similarity:</b> {c.similarity} <span className="muted">(not a probability)</span></div><div><b>Resolution:</b> {c.resolution_available?c.resolution:"No actual resolution recorded"}</div><div><b>Submitted:</b> {c.submitted_date||"Unavailable"}</div><div><b>Resolved:</b> {c.resolution_date||"Unavailable"}</div><div><b>Provenance:</b> {c.provenance||"Unavailable"} {c.synthetic_demo?"(Synthetic demo)":""}</div><div className="rationale">{c.rationale}</div></div>)}</div>:<div className="empty">{similarCases.message||"No eligible historical cases were retrieved."}</div>}<h3>Evidence attachments</h3>{selected.attachments?.length?selected.attachments.map(a=> <div className="attachment-row" key={a.id}>{a.kind}: {a.original_name} ({Math.round(a.size_bytes/1024)} KB)</div>):<div className="empty">No attachments.</div>}<div className="actions"><button onClick={()=>update("In Progress")}>Start Work</button><button onClick={()=>update("Resolved")}>Resolve Grievance</button><button onClick={()=>update("Escalated")}>Escalate Dispute</button></div></div>}
  </div>
}

function AgentIntelligence(){
  const [latest,setLatest]=useState(null);
  const [report,setReport]=useState(null);
  useEffect(()=>{api("/grievances?page=1&page_size=1").then(d=>{const row=d.items?.[0];if(row)api(`/agent2/decision/${row.grievance_id}`).then(setLatest).catch(()=>setLatest(row.decision||null));}).catch(()=>setLatest(null));api("/agent2/evaluation-report").then(setReport).catch(()=>setReport(null));},[]);
  const stages=[["1","Intake & Understanding","Implemented"],["2","Decision & Policy Engine","Implemented"],["3","Duplicate Detection","Future implementation"],["4","Evidence Verification","Future implementation"],["5","SLA & Escalation","Future implementation"],["6","Resolution & Closure","Future implementation"]];
  return <div className="content"><h1>AI Agent Intelligence Centre</h1><div className="workflow">{stages.map(([n,t,s],i)=><div className={`stage ${n==="1"||n==="2"?"implemented":""}`} key={n}><b>{n}</b><h3>{t}</h3><p>{s}</p>{i<5&&<ChevronRight/>}</div>)}</div><div className="panel"><h2>Agent 1 – Intake Result</h2><div className="agent-grid"><Info label="Intake result" value="Conversational policy-driven intake"/><Info label="Extracted complaint information" value="Original text, language, location, urgency, answers"/><Info label="Identified category" value="Actual V4 category master"/><Info label="Missing information" value="Dynamic required fields"/><Info label="Clarification requirement" value="Category clarification when unclear"/><Info label="Validation result" value="Text, integer, boolean and enum validation"/><Info label="Complaint summary" value="Structured draft shown for review"/><Info label="Citizen confirmation status" value="Pending / confirmed"/><Info label="Handoff status" value="ready_for_agent_2"/><Info label="Agent 2" value="Decision engine implemented"/></div></div><div className="panel"><h2>Agent 2 – Decision Engine</h2>{latest?<div className="decision-panel"><DecisionBadge decision={latest.decision}/><div><b>Latest grievance:</b> {latest.grievance_id||"Unavailable"}</div><div><b>Human review:</b> {latest.human_review_required?"Required":"Not required"}</div><div><b>Auto-processing:</b> {latest.automated_processing_eligible?"Eligible":"Not eligible"}</div><div><b>Auto-close:</b> {latest.auto_close_allowed?"Allowed":"Not allowed"}</div><div><b>Readiness score:</b> {latest.readiness_score}/100</div><div><b>Confidence calibrated:</b> {latest.confidence_calibrated?"Yes":"No"}</div><div><b>Reason codes:</b> {latest.reason_codes?.join(", ")||"None"}</div></div>:<div className="empty">No Agent 2 decision available.</div>}<div className="agent-grid"><Info label="Provider" value={report?.provider||"Unavailable"}/><Info label="Model" value={report?.model||"Unavailable"}/><Info label="Calibration" value={report?.calibration_status||"Not established"}/><Info label="Readiness" value="Rule-based 40/25/20/15"/><Info label="Sensitive invariant" value="Sensitive grievances cannot be automatically closed"/><Info label="Labelled dataset" value={report?.labelled_dataset||"Unavailable"}/><Info label="Measured accuracy" value="Unavailable — no labelled dataset"/><Info label="Current policy categories" value={report?.current_policy_categories??"Unavailable"}/></div></div></div>
}
function DecisionBadge({decision}){return <div className={`decision-badge ${decision==="AUTO_PROCESS_ELIGIBLE"?"eligible":decision==="HUMAN_REVIEW_REQUIRED"?"review":"policy"}`}>{decision||"Unavailable"}</div>}
function Info({label,value}){return <div className="info"><span>{label}</span><b>{value}</b></div>}
function Unavailable({title}){return <div className="content"><h1>{title}</h1><div className="panel empty"><AlertTriangle/> This page is not connected to a corresponding backend workflow. No fabricated data is shown.</div></div>}

export default function App(){
  const navigate=useNavigate();
  const [role,setRole]=useState(null);
  const [checking,setChecking]=useState(true);
  useEffect(()=>{const token=localStorage.getItem("janseva_token");if(!token){clearSession();setRole(null);setChecking(false);return;}api("/auth/me").then(d=>{setRole(d.role);localStorage.setItem("janseva_role",d.role);}).catch(()=>{clearSession();setRole(null);}).finally(()=>setChecking(false));},[]);
  const logout=()=>{clearSession();setRole(null);navigate("/");};
  if(checking)return <div className="login-page"><div className="login-card"><h1>Loading JANSEVA AI…</h1></div></div>;
  if(!role)return <Login onRole={setRole}/>;
  return role==="officer"?<OfficerDashboard onLogout={logout}/>:<CitizenDashboard onLogout={logout}/>;
}
