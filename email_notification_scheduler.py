"""Email Notification Scheduler - Python 3.10+, standard library only.

Set SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM and optionally
SMTP_SECURITY (starttls, ssl, none). All times use the computer's local timezone.
"""
import csv
import os
import re
import smtplib
import sqlite3
import ssl
import threading
import tkinter as tk
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from tkinter import ttk, messagebox, filedialog

DB_PATH = Path(__file__).with_name('scheduler.db')
DATE_FMT = '%Y-%m-%d %H:%M'
EMAIL_RE = re.compile(r'^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$')


def now_string():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def parse_recipients(value):
    addresses = [x.strip() for x in re.split(r'[,;]', value) if x.strip()]
    if not addresses or len(addresses) > 50 or any(not EMAIL_RE.fullmatch(x) for x in addresses):
        raise ValueError('Enter 1 to 50 valid email addresses separated by commas.')
    return addresses


def parse_date(value):
    try:
        return datetime.strptime(value.strip(), DATE_FMT)
    except ValueError as exc:
        raise ValueError('Date must be YYYY-MM-DD HH:MM (local computer time).') from exc


def next_due(previous, recurrence):
    """Advance past missed intervals, never flood recipients with catch-up sends."""
    due = parse_date(previous)
    now = datetime.now()
    if recurrence == 'daily':
        days = max(1, (now.date() - due.date()).days)
        due += timedelta(days=days)
        while due <= now:
            due += timedelta(days=1)
    elif recurrence == 'weekly':
        weeks = max(1, (now.date() - due.date()).days // 7)
        due += timedelta(weeks=weeks)
        while due <= now:
            due += timedelta(weeks=1)
    elif recurrence == 'monthly':
        # Keep the original day of month when possible, clamp to month length.
        import calendar
        original_day = due.day
        while due <= now:
            year, month = due.year, due.month + 1
            if month == 13:
                year, month = year + 1, 1
            day = min(original_day, calendar.monthrange(year, month)[1])
            due = due.replace(year=year, month=month, day=day)
    else:
        return None
    return due.strftime(DATE_FMT)


class Store:
    def __init__(self, path=DB_PATH):
        self.path = path
        self.lock = threading.RLock()
        with self.connect() as con:
            con.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, recipients TEXT NOT NULL,
                subject TEXT NOT NULL, body TEXT NOT NULL, due TEXT NOT NULL,
                recurrence TEXT NOT NULL DEFAULT 'once', status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                last_sent TEXT NOT NULL DEFAULT '', created TEXT NOT NULL)''')
            con.execute('''CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, timestamp TEXT,
                event TEXT, detail TEXT)''')

    def connect(self):
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    def add(self, recipients, subject, body, due, recurrence):
        with self.lock, self.connect() as con:
            cur = con.execute('INSERT INTO jobs (recipients,subject,body,due,recurrence,created) VALUES (?,?,?,?,?,?)',
                              (recipients, subject, body, due, recurrence, now_string()))
            self.log(con, cur.lastrowid, 'scheduled', subject)

    def update(self, job_id, recipients, subject, body, due, recurrence):
        with self.lock, self.connect() as con:
            cur = con.execute('''UPDATE jobs SET recipients=?,subject=?,body=?,due=?,recurrence=?,
                status='pending',attempts=0,last_error='' WHERE id=? AND status IN ('pending','failed','cancelled')''',
                (recipients, subject, body, due, recurrence, job_id))
            if not cur.rowcount:
                raise ValueError('This job cannot be edited while sending or after completion.')
            self.log(con, job_id, 'edited', subject)

    @staticmethod
    def log(con, job_id, event, detail):
        con.execute('INSERT INTO events (job_id,timestamp,event,detail) VALUES (?,?,?,?)',
                    (job_id, now_string(), event, detail[:500]))

    def jobs(self):
        with self.lock, self.connect() as con:
            return [dict(r) for r in con.execute('SELECT * FROM jobs ORDER BY due ASC,id DESC')]

    def events(self):
        with self.lock, self.connect() as con:
            return [dict(r) for r in con.execute('SELECT * FROM events ORDER BY id DESC LIMIT 200')]

    def change_status(self, job_id, status):
        with self.lock, self.connect() as con:
            row = con.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row or row['status'] == 'sending':
                raise ValueError('Job is currently sending or no longer exists.')
            if status == 'pending' and row['status'] not in ('failed','cancelled'):
                raise ValueError('Only failed or cancelled jobs can be retried.')
            if status == 'cancelled' and row['status'] not in ('pending','failed'):
                raise ValueError('Only pending or failed jobs can be cancelled.')
            con.execute('UPDATE jobs SET status=?,attempts=0,last_error=? WHERE id=?',
                        (status, '', job_id))
            self.log(con, job_id, status, 'Manual status change')

    def claim_due(self):
        """Claim one job atomically. Failed jobs require manual retry."""
        with self.lock, self.connect() as con:
            row = con.execute("SELECT * FROM jobs WHERE status='pending' AND due<=? ORDER BY due,id LIMIT 1",
                              (datetime.now().strftime(DATE_FMT),)).fetchone()
            if not row:
                return None
            con.execute("UPDATE jobs SET status='sending',attempts=attempts+1 WHERE id=?", (row['id'],))
            self.log(con, row['id'], 'sending', row['subject'])
            return dict(row)

    def finish(self, job, error=None):
        with self.lock, self.connect() as con:
            if error:
                con.execute("UPDATE jobs SET status='failed',last_error=? WHERE id=?", (str(error)[:500],job['id']))
                self.log(con, job['id'], 'failed', str(error))
            else:
                next_time = next_due(job['due'], job['recurrence'])
                if next_time:
                    con.execute("UPDATE jobs SET status='pending',due=?,last_sent=?,last_error='' WHERE id=?",
                                (next_time, now_string(), job['id']))
                else:
                    con.execute("UPDATE jobs SET status='sent',last_sent=?,last_error='' WHERE id=?",
                                (now_string(), job['id']))
                self.log(con, job['id'], 'sent', job['subject'])

    def recover_interrupted(self):
        with self.lock, self.connect() as con:
            rows = con.execute("SELECT id FROM jobs WHERE status='sending'").fetchall()
            for row in rows:
                con.execute("UPDATE jobs SET status='failed',last_error=? WHERE id=?",
                            ('Delivery outcome unknown after interruption; verify before retry.', row['id']))
                self.log(con, row['id'], 'interrupted', 'Check recipient before retrying')


def smtp_config():
    host = os.getenv('SMTP_HOST','').strip()
    user = os.getenv('SMTP_USER','').strip()
    password = os.getenv('SMTP_PASSWORD','')
    sender = os.getenv('SMTP_FROM','').strip() or user
    security = os.getenv('SMTP_SECURITY','starttls').lower().strip()
    try:
        port = int(os.getenv('SMTP_PORT', '465' if security == 'ssl' else '587'))
    except ValueError as exc:
        raise ValueError('SMTP_PORT must be an integer.') from exc
    if not host or not sender or not EMAIL_RE.fullmatch(sender):
        raise ValueError('Set SMTP_HOST and a valid SMTP_FROM (or SMTP_USER).')
    if security not in ('starttls','ssl','none'):
        raise ValueError('SMTP_SECURITY must be starttls, ssl or none.')
    if bool(user) != bool(password):
        raise ValueError('Set both SMTP_USER and SMTP_PASSWORD, or neither.')
    return host, port, user, password, sender, security


def send_email(recipients, subject, body):
    host, port, user, password, sender, security = smtp_config()
    message = EmailMessage()
    message['From'] = sender
    message['To'] = ', '.join(parse_recipients(recipients))
    message['Subject'] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    if security == 'ssl':
        client = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=20)
    with client as smtp:
        if security == 'starttls':
            smtp.starttls(context=context)
        if user:
            smtp.login(user, password)
        smtp.send_message(message)


class Application:
    def __init__(self, root):
        self.root = root
        self.root.title('Email Notification Scheduler | Project 013')
        self.root.geometry('1100x730')
        self.root.minsize(850, 580)
        self.store = Store()
        self.store.recover_interrupted()
        self.running = False
        self.busy = False
        self.edit_id = None
        self.closing = False
        self.bg = '#f3f6fb'
        self.navy = '#102540'
        self.blue = '#2563eb'
        root.configure(bg=self.bg)
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('Treeview', rowheight=29, font=('Arial',10), background='white', fieldbackground='white')
        style.configure('Treeview.Heading', font=('Arial',10,'bold'), background='#e5eefc', foreground=self.navy)
        style.configure('TNotebook.Tab', padding=(16,9))
        self.build()
        self.refresh()
        self.root.after(1000, self.tick)
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    def build(self):
        header = tk.Frame(self.root,bg=self.navy,height=78)
        header.pack(fill='x')
        tk.Label(header,text='✉  Email Notification Scheduler',font=('Arial',20,'bold'),
                 fg='white',bg=self.navy).pack(side='left',padx=25,pady=20)
        self.state_label = tk.Label(header,text='● Scheduler paused',fg='#fbbf24',bg=self.navy,font=('Arial',11,'bold'))
        self.state_label.pack(side='right',padx=25)
        bar = tk.Frame(self.root,bg=self.bg)
        bar.pack(fill='x',padx=18,pady=10)
        for title,cmd in [('▶ Start',self.start),('⏸ Pause',self.pause),('↻ Refresh',self.refresh),
                          ('⇩ Export CSV',self.export),('✉ Test SMTP',self.test_smtp)]:
            tk.Button(bar,text=title,command=cmd,bg=self.blue if title.startswith('▶') else 'white',
                      fg='white' if title.startswith('▶') else self.navy,relief='flat',padx=14,pady=9).pack(side='left',padx=4)
        self.summary = tk.Label(bar,text='',bg=self.bg,fg=self.navy,font=('Arial',11,'bold'))
        self.summary.pack(side='right',padx=10)
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both',expand=True,padx=18,pady=(0,12))
        dashboard = tk.Frame(self.tabs,bg='white')
        compose = tk.Frame(self.tabs,bg='white')
        history = tk.Frame(self.tabs,bg='white')
        settings = tk.Frame(self.tabs,bg='white')
        self.tabs.add(dashboard,text='  Dashboard  ')
        self.tabs.add(compose,text='  Compose / Edit  ')
        self.tabs.add(history,text='  Activity Log  ')
        self.tabs.add(settings,text='  SMTP Help  ')
        self.build_dashboard(dashboard)
        self.build_compose(compose)
        self.build_history(history)
        self.build_settings(settings)
        self.status = tk.StringVar(value='Ready. Configure SMTP environment variables before sending.')
        tk.Label(self.root,textvariable=self.status,bg=self.navy,fg='white',anchor='w',padx=16,pady=9).pack(fill='x')

    def build_dashboard(self, parent):
        tk.Label(parent,text='Scheduled Emails',font=('Arial',16,'bold'),bg='white',fg=self.navy).pack(anchor='w',padx=15,pady=(15,8))
        cols=('id','subject','recipients','due','recurrence','status','attempts')
        self.tree=ttk.Treeview(parent,columns=cols,show='headings',selectmode='browse')
        sizes=(45,220,230,150,90,95,65)
        for col,width in zip(cols,sizes):
            self.tree.heading(col,text=col.title())
            self.tree.column(col,width=width,minwidth=45,anchor='w')
        self.tree.pack(fill='both',expand=True,padx=15,pady=6)
        controls=tk.Frame(parent,bg='white')
        controls.pack(fill='x',padx=15,pady=12)
        for text,command in [('Edit Selected',self.edit),('Cancel Selected',self.cancel),
                             ('Retry Selected',self.retry),('Show Error',self.show_error),('Refresh',self.refresh)]:
            tk.Button(controls,text=text,command=command,bg='#e8efff',fg=self.navy,
                      relief='flat',padx=12,pady=9).pack(side='left',padx=4)

    def build_compose(self, parent):
        wrap=tk.Frame(parent,bg='white')
        wrap.pack(fill='both',expand=True,padx=24,pady=14)
        tk.Label(wrap,text='Compose Scheduled Email',font=('Arial',16,'bold'),fg=self.navy,bg='white').pack(anchor='w',pady=(0,12))
        self.entries={}
        for label,key in [('Recipients (comma-separated)','recipients'),('Subject','subject'),('Send at (YYYY-MM-DD HH:MM)','due')]:
            tk.Label(wrap,text=label,bg='white',fg=self.navy).pack(anchor='w',pady=(7,3))
            ent=ttk.Entry(wrap,font=('Arial',11))
            ent.pack(fill='x')
            self.entries[key]=ent
        self.entries['due'].insert(0,(datetime.now()+timedelta(hours=1)).strftime(DATE_FMT))
        tk.Label(wrap,text='Repeat',bg='white',fg=self.navy).pack(anchor='w',pady=(9,3))
        self.recurrence=ttk.Combobox(wrap,values=['once','daily','weekly','monthly'],state='readonly')
        self.recurrence.set('once')
        self.recurrence.pack(fill='x')
        tk.Label(wrap,text='Message',bg='white',fg=self.navy).pack(anchor='w',pady=(9,3))
        self.body=tk.Text(wrap,height=9,wrap='word',font=('Arial',11),relief='solid',bd=1)
        self.body.pack(fill='both',expand=True)
        buttons=tk.Frame(wrap,bg='white')
        buttons.pack(fill='x',pady=12)
        tk.Button(buttons,text='Save Schedule',command=self.save,bg=self.blue,fg='white',
                  relief='flat',padx=20,pady=10).pack(side='left')
        tk.Button(buttons,text='Clear Form',command=self.clear_form,bg='#e8efff',fg=self.navy,
                  relief='flat',padx=20,pady=10).pack(side='left',padx=12)

    def build_history(self,parent):
        cols=('timestamp','job_id','event','detail')
        self.logtree=ttk.Treeview(parent,columns=cols,show='headings')
        for col,width in zip(cols,(170,75,110,650)):
            self.logtree.heading(col,text=col.title())
            self.logtree.column(col,width=width)
        self.logtree.pack(fill='both',expand=True,padx=15,pady=15)

    def build_settings(self,parent):
        help_text='''SMTP credentials are read from environment variables, not saved in SQLite.\n\nRequired: SMTP_HOST, SMTP_PORT, SMTP_FROM\nOptional: SMTP_USER, SMTP_PASSWORD, SMTP_SECURITY (starttls / ssl / none)\n\nGmail example:\nSMTP_HOST=smtp.gmail.com\nSMTP_PORT=587\nSMTP_SECURITY=starttls\nSMTP_USER=youraddress@gmail.com\nSMTP_PASSWORD=your-app-password\nSMTP_FROM=youraddress@gmail.com\n\nFor Gmail, use an App Password when supported, not your regular account password.\nSet variables in the terminal BEFORE starting the application.\n\nScheduled times use your computer's LOCAL timezone.\nThe app must stay open and the computer must be awake.\nA failed email requires manual retry; this prevents automatic duplicate deliveries.\nAfter an interruption during sending, delivery is marked uncertain: verify before retrying.\nRecurring monthly dates at month-end are adjusted to valid days.\n\nUse only with recipients who have agreed to receive your emails.'''
        tk.Label(parent,text=help_text,justify='left',anchor='nw',font=('Arial',11),
                 fg=self.navy,bg='white').pack(fill='both',expand=True,padx=30,pady=25)

    def selected(self):
        selected=self.tree.selection()
        if not selected:
            messagebox.showinfo('Select a job','Select a job from the Dashboard first.')
            return None
        job_id=int(self.tree.item(selected[0],'values')[0])
        return next((j for j in self.store.jobs() if j['id']==job_id),None)

    def save(self):
        try:
            recipients=', '.join(parse_recipients(self.entries['recipients'].get()))
            subject=self.entries['subject'].get().strip()
            body=self.body.get('1.0','end-1c').strip()
            due=self.entries['due'].get().strip()
            parse_date(due)
            if not subject or not body or len(subject)>250:
                raise ValueError('Enter a subject (max 250 characters) and message.')
            recurrence=self.recurrence.get()
            if recurrence not in ('once','daily','weekly','monthly'):
                raise ValueError('Invalid recurrence.')
            if parse_date(due) <= datetime.now():
                raise ValueError('Choose a future date and time.')
            if self.edit_id is None:
                self.store.add(recipients,subject,body,due,recurrence)
            else:
                self.store.update(self.edit_id,recipients,subject,body,due,recurrence)
            self.clear_form()
            self.refresh()
            self.tabs.select(0)
            self.status.set('Email schedule saved successfully.')
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror('Unable to save',str(exc))

    def clear_form(self):
        self.edit_id=None
        for ent in self.entries.values():
            ent.delete(0,'end')
        self.entries['due'].insert(0,(datetime.now()+timedelta(hours=1)).strftime(DATE_FMT))
        self.body.delete('1.0','end')
        self.recurrence.set('once')

    def edit(self):
        job=self.selected()
        if not job:return
        if job['status'] not in ('pending','failed','cancelled'):
            messagebox.showwarning('Cannot edit','This job is sending or already sent.')
            return
        self.clear_form()
        self.edit_id=job['id']
        for key in self.entries:
            self.entries[key].insert(0,job[key]) if key!='due' else None
        self.entries['due'].insert(0,job['due'])
        self.recurrence.set(job['recurrence'])
        self.body.insert('1.0',job['body'])
        self.tabs.select(1)

    def cancel(self):
        job=self.selected()
        if job and messagebox.askyesno('Cancel','Cancel this scheduled notification?'):
            try:self.store.change_status(job['id'],'cancelled');self.refresh()
            except ValueError as exc:messagebox.showerror('Error',str(exc))

    def retry(self):
        job=self.selected()
        if job and messagebox.askyesno('Retry','Retry this job? Verify it was not already delivered.'):
            try:self.store.change_status(job['id'],'pending');self.refresh()
            except ValueError as exc:messagebox.showerror('Error',str(exc))

    def show_error(self):
        job=self.selected()
        if job:messagebox.showinfo('Delivery details',job['last_error'] or 'No error recorded.')

    def refresh(self):
        for row in self.tree.get_children():self.tree.delete(row)
        jobs=self.store.jobs()
        for job in jobs:
            self.tree.insert('', 'end',values=(job['id'],job['subject'],job['recipients'],job['due'],
                                                job['recurrence'],job['status'],job['attempts']))
        for row in self.logtree.get_children():self.logtree.delete(row)
        for event in self.store.events():
            self.logtree.insert('','end',values=(event['timestamp'],event['job_id'],event['event'],event['detail']))
        counts={s:sum(j['status']==s for j in jobs) for s in ('pending','sent','failed','cancelled','sending')}
        self.summary.configure(text=f"Pending {counts['pending']}  |  Sent {counts['sent']}  |  Failed {counts['failed']}")

    def start(self):
        self.running=True
        self.state_label.configure(text='● Scheduler active',fg='#4ade80')
        self.status.set('Monitoring scheduled emails. Leave the application running.')

    def pause(self):
        self.running=False
        self.state_label.configure(text='● Scheduler paused',fg='#fbbf24')
        self.status.set('Scheduler paused. An in-progress email may finish.')

    def tick(self):
        if self.closing:return
        if self.running and not self.busy:
            job=self.store.claim_due()
            if job:
                self.busy=True
                threading.Thread(target=self.deliver,args=(job,),daemon=True).start()
        self.root.after(1000,self.tick)

    def deliver(self,job):
        error=None
        try:send_email(job['recipients'],job['subject'],job['body'])
        except Exception as exc:error=exc
        self.store.finish(job,error)
        if not self.closing:
            try:self.root.after(0,lambda:self.completed(job,error))
            except RuntimeError:pass

    def completed(self,job,error):
        self.busy=False
        self.status.set(f"Job #{job['id']}: " + (f'FAILED: {error}' if error else 'sent successfully'))
        self.refresh()

    def test_smtp(self):
        address=tk.simpledialog.askstring('SMTP test','Send a test email to which address?',parent=self.root)
        if not address:return
        try:parse_recipients(address)
        except ValueError as exc:messagebox.showerror('Invalid address',str(exc));return
        self.status.set('Sending SMTP test email...')
        def worker():
            try:send_email(address,'SMTP Test — Email Notification Scheduler','Your SMTP configuration is working.')
            except Exception as exc:msg=f'SMTP test failed: {exc}'
            else:msg='SMTP test email accepted by server.'
            if not self.closing:
                try:self.root.after(0,lambda:self.status.set(msg))
                except RuntimeError:pass
        threading.Thread(target=worker,daemon=True).start()

    def export(self):
        path=filedialog.asksaveasfilename(defaultextension='.csv',filetypes=[('CSV files','*.csv')],
                                          initialfile='email_schedule.csv')
        if not path:return
        try:
            jobs=self.store.jobs()
            with open(path,'w',newline='',encoding='utf-8-sig') as f:
                fields=['id','recipients','subject','due','recurrence','status','attempts','last_error','last_sent','created']
                writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore')
                writer.writeheader();writer.writerows(jobs)
            self.status.set(f'Exported {len(jobs)} records to {path}')
        except OSError as exc:messagebox.showerror('Export failed',str(exc))

    def close(self):
        if self.busy and not messagebox.askyesno('Email in progress','An email may still be sending. Close anyway?'):
            return
        self.closing=True
        self.root.destroy()


def main():
    # Import here to keep the GUI dependency local and explicit.
    import tkinter.simpledialog
    root=tk.Tk()
    Application(root)
    root.mainloop()

if __name__=='__main__':
    main()
