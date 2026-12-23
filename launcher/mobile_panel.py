"""Local-only operator panel. Codes and subscriptions are never written to the status log."""
import asyncio
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path


def show(control,loop):
    root=tk.Tk()
    root.title("Codex 모바일 연결")
    root.geometry("515x690")
    root.minsize(465,620)
    root.configure(bg="#eef3f2")
    root.option_add("*Font",("Malgun Gothic",10))
    def label(parent,text,**kw):
        w=tk.Label(parent,text=text,bg="#eef3f2",fg="#10333a",justify="left",wraplength=450,**kw)
        w.pack(fill="x",pady=3)
        return w
    frame=tk.Frame(root,bg="#eef3f2")
    frame.pack(fill="both",expand=True,padx=22,pady=12)
    status=label(frame,"Codex 연결 확인 중",font=("Malgun Gothic",13,"bold"))
    label(frame,"1   별도 시험 대화로 연결을 확인합니다. 휴대폰은 필요 없습니다.")
    pending=None
    operation=None
    paths=[]
    paired=False
    def action(op):
        nonlocal pending,operation
        if pending is not None:
            return
        if op=="test" and not messagebox.askokcancel("공유 서버 시험",
             "현재 공유 서버의 새 시험 대화에서 로컬 모의 모델을 사용합니다.\n"
             "기존 작업을 선택하지 않습니다. 시험 대화 기록이 남을 수 있습니다.\n"
             "임시 폴더에서 고정 문구 REMOTE_FIXTURE_OK 출력만 한 번 승인합니다."):
            return
        if op=="pair":
            if not paths:
                return messagebox.showinfo("프로젝트 선택","먼저 공유할 프로젝트 폴더를 추가하세요.")
            if not messagebox.askokcancel("모바일 제어 허용",
                "선택한 프로젝트의 최근 대화 조회·열기, 명령·사진 전송과 승인 응답을 한 기기에 허용합니다.\n"
                "프로젝트 이전으로 작업 폴더가 사라진 대화는 읽기 전용으로 표시합니다.\n"
                "대화에서 참조한 프로젝트의 이미지·문서와 해당 대화의 시각화 파일도 표시합니다.\n"
                "연결 후에는 시간 제한이 없습니다. 기기 연결을 해제하거나 Codex를 종료하면 권한이 사라집니다.\n"
                "Tailscale 전용 IP의 HTTPS 18443을 사용합니다. Serve는 변경하지 않습니다.\n"
                "기존 DNS 이름의 TLS 인증서를 요청합니다. 필요한 경우 발급·갱신되며 인증서 투명성 로그에 이름이 공개될 수 있습니다."):
                return
        info.config(text={"test":"시험 중…","pair":"전용 HTTPS 연결 준비 중…","off":"해제 중…"}[op])
        operation=op
        pending=asyncio.run_coroutine_threadsafe(control.action(op,paths.copy()),loop)

    test=ttk.Button(frame,text="공유 서버 시험",command=lambda:action("test"))
    test.pack(anchor="w",pady=4)
    label(frame,"2   모바일에서 제어할 프로젝트 폴더만 추가하세요.")
    folders=tk.Listbox(frame,height=3,exportselection=False)
    folders.pack(fill="x",pady=4)
    def add():
        chosen=filedialog.askdirectory(title="허용할 프로젝트 폴더",mustexist=True)
        if chosen:
            path=Path(chosen).resolve()
            if path not in paths:
                paths.append(path)
                folders.insert(tk.END,str(path))
    def remove():
        if folders.curselection():
            index=folders.curselection()[0]
            paths.pop(index)
            folders.delete(index)
    bar=tk.Frame(frame,bg="#eef3f2")
    bar.pack(fill="x")
    def button(title,cmd):
        w=ttk.Button(bar,text=title,command=cmd)
        w.pack(side="left",padx=(0,5))
        return w
    controls=[button("폴더 추가",add),button("선택 제거",remove),button("연결 코드 발급",lambda:action("pair"))]
    off=button("연결 해제",lambda:action("off"))
    info=label(frame,"기본 상태는 미공개입니다. PC에서 연결을 해제할 수 있습니다.")
    address=label(frame,"")
    code=label(frame,"",font=("Consolas",18,"bold"))
    qr=tk.Label(frame,bg="#eef3f2")
    qr.pack()
    def update():
        nonlocal pending,paired
        if control.stop.is_set():
            root.destroy()
            return
        data=control.record.data
        status.config(text="Codex   ·   "+data["status"]+("    작업 ID 일치" if data["status"]=="LIVE" else ""))
        mobile=control.mobile
        active=mobile is not None and not mobile.closed
        if pending and pending.done():
            try:
                text,pair=pending.result()
                info.config(text=text)
                if pair:
                    import qrcode
                    from PIL import ImageTk
                    address.config(text=pair[0])
                    code.config(text=pair[1]+"  (5분)")
                    image=qrcode.make(pair[0]).get_image().resize((195,195),resample=0)
                    qr.image=ImageTk.PhotoImage(image)
                    qr.config(image=qr.image)
                    paired=True
            except Exception as exc:
                if operation=="test":
                    info.config(text="공유 서버 시험 실패 · "+type(exc).__name__+" · output 폴더의 시험 기록을 확인하세요.")
                elif operation=="pair":
                    info.config(text="기기 연결 실패 · "+type(exc).__name__+" · 서버와 Tailscale HTTPS 상태를 확인하세요.")
                else:
                    info.config(text="연결 해제 확인 실패 · "+type(exc).__name__)
            pending=None
        if paired and (not active or mobile.token):
            qr.config(image="")
            qr.image=None
            code.config(text="")
            if not active:
                address.config(text="")
                info.config(text="연결이 종료되었습니다.")
                paired=False
            elif not pending:
                info.config(text="기기 연결됨 · 시간 제한 없음" if mobile.socket else "기기 재접속 대기 · 시간 제한 없음 · 선택한 대화 알림 유지")
        for w in [*controls,test]:
            w.config(state="disabled" if pending or active else "normal")
        off.config(state="normal" if active and not pending else "disabled")
        root.after(500,update)

    root.protocol("WM_DELETE_WINDOW",root.iconify)
    root.after(10,update)
    root.mainloop()
