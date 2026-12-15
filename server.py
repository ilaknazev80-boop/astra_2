"""RIFT / Port 17. Single-process multiplayer server, 60 Hz simulation, 20 Hz snapshots."""
import asyncio
import contextlib
import json
import math
import os
import random
import re
import secrets
import time
import sys
from pathlib import Path
from aiohttp import web, WSMsgType

ROOT = Path(__file__).resolve().parent
DATA = json.loads((ROOT / "arena.json").read_text(encoding="utf-8"))
BOXES, GEAR = DATA["bounds"], DATA["gear"]
SPAWNS = [(0, 17.2), (0, -17.9), (-14.5, 9.5), (14.3, -17.4),
          (14.3, 10.1), (-14, -14), (-7.6, -7.5), (10.4, 6.7),
          (-1.6, 8.3), (2, -11.8), (-7, 17), (8.4, -11.8)]
CAP, TARGET, DURATION = 8, 15, 300
DT = 1/60
rooms = {}
alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

def randcode():
    return ''.join(secrets.choice(alphabet) for _ in range(6))

def integer(v, lo, hi, default=0):
    return v if type(v) is int and lo <= v <= hi else default

def angle(v, limit):
    if type(v) not in (int,float) or not -1e8 < v < 1e8:
        return 0
    return max(-limit,min(limit,v))

def pack(data):
    return json.dumps(data,ensure_ascii=False,separators=(',',':'))

def weapon(i, mod, mag):
    w = GEAR[i]
    return dict(size=math.floor(w["size"] * [1,1.38,.8][mag] + .5),
                reload=w['time']*[1,1.29,.64][mag],
                period=60/round(w['rate'] * (1.12 if mod==0 else 1)),
                damage=w['dmg']+(5 if mod==2 else 0),
                bloom=w['bloom'] * (.68 if mod==1 else 1),
                kick=w['kick'] * [1,.59,1.24][mod])

def intersect(origin, direction, box):
    near, far = 0, 1000
    for v,d,l,h in zip(origin,direction,box[::2],box[1::2]):
        if abs(d)<1e-8:
            if not l<=v<=h:
                return 1000
            continue
        a,b=(l-v)/d,(h-v)/d
        near=max(near,min(a,b))
        far=min(far,max(a,b))
        if far<near:
            return 1000
    return near

def cast(o,v):
    nearest = -o[1]/v[1] if v[1] < -.0001 else 80
    for l,r,a,b,h in BOXES:
        nearest=min(nearest,intersect(o,v,(l,r,0,h,a,b)))
    return nearest

def advance(p,dt):
    k=p.keys
    x=int(bool(k&8))-int(bool(k&4))
    z=int(bool(k&1))-int(bool(k&2))
    down=bool(k&32)
    sprint=(bool(k&16) and z>0 and not (k&128))
    if (p.press&32 and p.floor and p.cd<=0 and z>0
            and math.hypot(p.vx,p.vz)>4.2):
        p.slide,p.cd,p.heading=.74,2.1,math.atan2(p.vx,-p.vz)
    if p.press&64 and p.floor:
        p.vy,p.floor,p.slide=6.9,False,0
    p.slide=max(0,p.slide-dt)
    p.cd=max(0,p.cd-dt)
    p.height+=((.79 if p.slide else 1.03 if down else 1.62)-p.height)*(1-math.exp(-dt*17))
    if p.slide:
        speed=3.1+8.9*(p.slide/.74)**.8
        p.vx,p.vz=math.sin(p.heading)*speed,-math.cos(p.heading)*speed
    else:
        speed=2.18 if down else 7.6 if sprint else 2.48 if k&512 else 5.88 if p.tool==3 else 5.25
        speed*=[1,1.065,.954][p.profile] if p.tool!=3 else 1
        speed*= (.52 if k&128 else 1)/max(1,math.hypot(x,z))
        ease=1-math.exp(-dt*(18 if p.floor else 4))
        c,s=math.cos(p.ang),math.sin(p.ang)
        p.vx+=((x*c+z*s)*speed-p.vx)*ease
        p.vz+=((x*s-z*c)*speed-p.vz)*ease
    p.vy-=18.8*dt
    p.y+=p.vy*dt
    ground=0
    for l,r,a,b,h in BOXES[4:]:
        if l-.299<p.x<r+.299 and a-.299<p.z<b+.299:
            ground=max(ground,h)
    p.floor=p.y<=ground
    if p.floor:
        p.y,p.vy=ground,0
    xx,zz=p.x+p.vx*dt,p.z+p.vz*dt
    for l,r,a,b,h in BOXES:
        if h>p.y+.021 and a-.3<p.z<b+.3 and l-.3<xx<r+.3:
            xx=l-.3 if p.vx>0 else r+.3
    for l,r,a,b,h in BOXES:
        if h>p.y+.021 and l-.3<xx<r+.3 and a-.3<zz<b+.3:
            zz=a-.3 if p.vz>0 else b+.3
    if p.slide and math.hypot(xx-p.x,zz-p.z)<dt*1.6:
        p.slide=0
    p.x,p.z=xx,zz

class Player:
    def __init__(self, hello, ws):
        self.ws=ws
        self.id=secrets.token_hex(3)
        self.name=re.sub(r'[^a-zA-Z0-9а-яА-ЯёЁ _.-]', '',str(hello.get('name','')))[:14].strip() or 'Игрок'
        self.primary=integer(hello.get('gun'),0,2)
        self.profile=integer(hello.get("profile"),0,2)
        self.skin=integer(hello.get('skin'),0,11)
        self.weapons={self.primary:weapon(self.primary,integer(hello.get('mod'),0,2),integer(hello.get('mag'),0,2)),3:weapon(3,0,0)}
        self.weapons[self.primary]["bloom"]*=[1,1.23,.69][self.profile]
        self.kills=self.deaths=self.life=self.time_id=0
        self.out=asyncio.Queue(6)
        self.last=time.monotonic()
        self.pending_aim=None
        self.hp=0

    def spawn(self,room):
        others=[p for p in room.players.values() if p!=self and p.hp]
        def rank(point):
            x,z=point
            distance=min((math.hypot(x-p.x,z-p.z) for p in others),default=100)
            return distance+random.random()*3
        self.x,self.z=max(SPAWNS,key=rank)
        self.ang=math.atan2(-self.x,self.z)
        self.pit=self.vx=self.vz=self.y=self.vy=0
        self.floor,self.height=True,1.62
        self.slide=self.heading=self.cd=self.load=self.lift=self.bloom=0
        self.hp,self.dead,self.shield=100,0,1.8
        self.life+=1
        self.tool=self.wanted=self.primary
        self.ammo={i:[w['size'],3*w['size']] for i,w in self.weapons.items()}
        self.keys=self.press=0
        self.cool=.18
        self.pending_aim=None

    def input(self,m):
        if m.get('life')!=self.life or not self.hp:
            return
        self.last=time.monotonic()
        k=integer(m.get('k'),0,2047)
        self.press|=k & ~self.keys
        self.keys=k
        self.ang=angle(m.get('a'),1e7)
        self.pit=angle(m.get('v'),1.48)
        self.wanted=3 if m.get('w')==3 else self.primary
        if k&256:
            self.pending_aim=(self.ang,self.pit)

    def update(self,room,dt):
        if not self.hp:
            self.dead-=dt
            if self.dead<=0:
                self.spawn(room)
            return
        if time.monotonic()-self.last>.42:
            self.keys=self.press=0
            self.pending_aim=None
        if self.tool!=self.wanted:
            self.tool=self.wanted
            self.load=0
            self.cool=max(self.cool,.32)
        self.shield=max(0,self.shield-dt)
        self.cool=max(-dt,self.cool-dt)
        self.lift*=math.exp(-dt*9.5)
        self.bloom=max(0,self.bloom-dt*5.2)
        advance(self,dt)
        w=self.weapons[self.tool]
        ammo=self.ammo[self.tool]
        if self.load>0:
            self.load=max(0,self.load-dt)
            if not self.load:
                n=min(w['size']-ammo[0],ammo[1])
                ammo[0]+=n
                ammo[1]-=n
        elif (self.press&1024 or not ammo[0]) and ammo[1]>0 and ammo[0]<w['size']:
            self.load=w['reload']
        elif (self.keys|self.press)&256 and self.cool<=1e-7 and ammo[0]:
            self.cool+=w['period']
            self.shield=0
            ammo[0]-=1
            self.fire(room,w)
        self.pending_aim=None
        self.press=0

    def fire(self,room,w):
        aiming=bool(self.keys&128)
        spread=(.00065+self.bloom*.0034+w['bloom']*(math.hypot(self.vx,self.vz)/5+(0 if self.floor else 1.33)))*(.32 if aiming else 1)
        a,v=self.pending_aim or (self.ang,self.pit)
        a+=random.uniform(-spread,spread)
        v+=self.lift+random.uniform(-spread,spread)
        self.lift=min(.068,self.lift+w['kick']*(.62 if aiming else 1))
        self.bloom=min(6,self.bloom+1)
        o=(self.x,self.y+self.height,self.z)
        d=(math.sin(a)*math.cos(v),math.sin(v),-math.cos(a)*math.cos(v))
        best,who,head=cast(o,d),None,False
        for other in room.players.values():
            if other==self or not other.hp or other.shield:
                continue
            x,y,z=other.x,other.y,other.z
            neck=y+other.height-.125
            a1=intersect(o,d,(x-.184,x+.184,neck,neck+.38,z-.184,z+.184))
            a2=intersect(o,d,(x-.30,x+.30,y+.06,neck,z-.30,z+.30))
            if min(a1,a2)<best:
                best,who,head=min(a1,a2),other,a1<a2
        frag=False
        if who:
            who.hp=max(0,who.hp-int(w['damage']*(3.1 if head else 1)))
            if not who.hp:
                frag=True
                who.deaths+=1
                who.dead=2.8
                self.kills+=1
        room.events.append([self.id,self.tool,[round(p+q*best,3) for p,q in zip(o,d)],who.id if who else '',head,frag])

    def summary(self):
        return [self.id,self.name,round(self.x,3),round(self.z,3),round(self.y,3),round(self.height,3),
                round(self.ang,4),self.hp,self.kills,self.deaths,self.tool,round(self.slide,2),
                round(self.shield,2),self.life,self.skin,round(self.pit,3)]

    def personal(self):
        return [self.ammo[self.primary],self.ammo[3],round(self.load,3),round(self.dead,2),
                round(self.vx,2),round(self.vz,2),round(self.cd,2),round(self.lift,4)]

class Room:
    def __init__(self,public):
        self.public=public
        self.code=randcode()
        while self.code in rooms:
            self.code=randcode()
        self.players={}
        self.events=[]
        self.phase='wait'
        self.left=DURATION
        self.n=0

    def enter(self,p):
        used={q.name for q in self.players.values()}
        base=p.name
        suffix=2
        while p.name in used:
            p.name=base[:11]+'·'+str(suffix)
            suffix+=1
        self.players[p.id]=p
        p.spawn(self)
        if self.phase=='wait' and len(self.players)>1:
            self.reset()

    def reset(self):
        self.n+=1
        self.events.clear()
        self.phase='play' if len(self.players)>1 else 'wait'
        self.left=DURATION
        for p in self.players.values():
            p.kills=p.deaths=p.hp=0
        for p in self.players.values():
            p.spawn(self)

    def update(self,dt):
        if self.phase=='over':
            self.left-=dt
            if self.left<=0:
                self.reset()
            return
        if self.phase=='play' and len(self.players)<2:
            self.reset()
        if self.phase=='play':
            self.left-=dt
        for p in self.players.values():
            p.update(self,dt)
            if p.kills>=TARGET or self.left<=0:
                self.phase='over'
                self.left=8
                break

    def send(self):
        frame=dict(t='frame',phase=self.phase,left=round(self.left,2),n=self.n,roster=[p.summary() for p in self.players.values()],events=self.events)
        for p in self.players.values():
            if p.out.full():
                p.out.get_nowait()
            p.out.put_nowait(pack(dict(frame,own=p.personal())))
        self.events=[]

async def sender(p):
    while True:
        await p.ws.send_str(await p.out.get())

async def connect(req):
    ws=web.WebSocketResponse(heartbeat=18,max_msg_size=2048,compress=False)
    await ws.prepare(req)
    p=room=tx=None
    try:
        hello=await asyncio.wait_for(ws.receive_json(),12)
        if not isinstance(hello,dict) or hello.get('t')!='join':
            return ws
        if hello.get('version')!=2:
            await ws.send_json(dict(t='error',msg='Обновите страницу для новой версии игры.'))
            return ws
        mode=hello.get('mode')
        if mode=='join':
            code=str(hello.get('code','')).strip().upper()
            room=rooms.get(code)
            if not room or len(room.players)>=CAP:
                await ws.send_json(dict(t='error',msg='Комната заполнена.' if room else 'Комната не найдена. Проверьте код или создайте новую.'))
                return ws
        elif mode=='quick':
            room=next((r for r in rooms.values() if r.public and len(r.players)<CAP and r.phase!='over'),None)
        elif mode!='create':
            return ws
        if not room:
            if len(rooms)>=64:
                await ws.send_json(dict(t='error',msg='Сервер занят. Попробуйте позже.'))
                return ws
            room=Room(mode=='quick')
            rooms[room.code]=room
        p=Player(hello,ws)
        room.enter(p)
        await ws.send_json(dict(t='joined',id=p.id,code=room.code,public=room.public))
        tx=asyncio.create_task(sender(p))
        rate=0
        tick=time.monotonic()
        async for message in ws:
            if message.type!=WSMsgType.TEXT:
                break
            now=time.monotonic()
            if now-tick>=1:
                rate=0
                tick=now
            rate+=1
            if rate>140:
                break
            data=json.loads(message.data)
            if not isinstance(data,dict):
                continue
            if data.get('t')=='ping':
                await ws.send_json({'t':'pong','id':integer(data.get('id'),0,2**53)})
            elif data.get('t')=='in' and room.phase!='over':
                p.input(data)
    except (ValueError,TypeError,asyncio.TimeoutError,ConnectionError,RecursionError):
        pass
    finally:
        if room and p:
            room.players.pop(p.id,None)
            if not room.players:
                rooms.pop(room.code,None)
        if tx:
            tx.cancel()
            with contextlib.suppress(asyncio.CancelledError,ConnectionError,RuntimeError):
                await tx
        await ws.close()
    return ws

async def tick_loop():
    deadline=time.monotonic()
    n=0
    while True:
        deadline+=DT
        n+=1
        for room in list(rooms.values()):
            room.update(DT)
            if n%3==0:
                room.send()
        if time.monotonic()-deadline>.18:
            deadline=time.monotonic()
        await asyncio.sleep(max(0,deadline-time.monotonic()))

async def lifecycle(app):
    if "--open" in sys.argv:
        import socket
        import webbrowser
        port=int(os.getenv("PORT","10000"))
        print("Open on this PC: http://127.0.0.1:%s/" % port)
        with contextlib.suppress(OSError):
            for address in set(socket.gethostbyname_ex(socket.gethostname())[2]):
                if not address.startswith("127."):
                    print("LAN address: http://%s:%s/" % (address,port))
        asyncio.get_running_loop().call_later(.75,webbrowser.open,"http://127.0.0.1:%s/" % port)
    task=asyncio.create_task(tick_loop())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

async def stop(app):
    sockets=[p.ws for r in rooms.values() for p in r.players.values()]
    await asyncio.gather(*(s.close(code=1001) for s in sockets),return_exceptions=True)

async def home(req):
    return web.FileResponse(ROOT/'index.html',headers={'Cache-Control':'no-cache'})

async def health(req):
    return web.json_response({'status':'ok','game':'RIFT','version':2})

def create_app():
    app=web.Application()
    app.router.add_get('/',home)
    app.router.add_get('/index.html',home)
    app.router.add_get('/RIFT.html',home)
    app.router.add_get('/ws',connect)
    app.router.add_get('/healthz',health)
    app.cleanup_ctx.append(lifecycle)
    app.on_shutdown.append(stop)
    return app

if __name__=='__main__':
    web.run_app(create_app(),host='0.0.0.0',port=int(os.getenv("PORT","10000")),access_log=None)
