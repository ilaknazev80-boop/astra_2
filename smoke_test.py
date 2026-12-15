"""Local two-way multiplayer checks. Run with python smoke_test.py."""
import asyncio
import math
import json
from aiohttp.test_utils import TestClient,TestServer
import server

async def until(ws,predicate,timeout=4):
    async with asyncio.timeout(timeout):
        while True:
            frame=await ws.receive_json()
            if predicate(frame):
                return frame

async def test():
    async with TestClient(TestServer(server.create_app())) as client:
        index=await (await client.get('/')).text()
        assert 'RIFT Online' in index
        assert (await (await client.get('/healthz')).json())['version']==2
        async def join(mode,code=''):
            ws=await client.ws_connect('/ws')
            await ws.send_json(dict(t='join',mode=mode,code=code,version=2,name='Риф',gun=0,mod=0,profile=0,mag=0))
            return ws,await ws.receive_json()
        a,h=await join('create')
        room=server.rooms[h['code']]
        assert not room.public
        assert (await a.receive_json())['phase']=='wait'
        b,hb=await join('join',h['code'])
        frame=await until(a,lambda v:v['phase']=='play')
        assert len(frame['roster'])==2
        alice,bob=[room.players[k['id']] for k in (h,hb)]
        assert alice.name!=bob.name
        a1,b1=alice.id,bob.id
        # Arrange a clear test lane in this local test server.
        alice.x,alice.z,bob.x,bob.z=-3,18,-3,14.7
        alice.shield=bob.shield=alice.cool=0
        async def send(keys,angle=0,pitch=0,w=0):
            await a.send_json(dict(t='in',k=keys,a=angle,v=pitch,life=alice.life,w=w))
        await send(256)
        await send(0)
        cond=lambda m:any(e[0]==a1 and e[3]==b1 and e[-1] for e in m.get('events',[]))
        frame1,frame2=await asyncio.gather(until(a,cond),until(b,cond))
        assert frame1['roster']==frame2['roster']
        assert alice.kills==1 and bob.deaths==1
        assert frame1['own'][0][0]==29
        await send(1024)
        await send(0)
        await until(a,lambda m:m['own'][2]>1)
        await until(a,lambda m:m['own'][0]==[30,89])
        await until(a,lambda m:m['roster'][1][7]==100)
        print('Two clients saw the same frag, reload and respawn')
        await send(17,math.pi/2)
        await asyncio.sleep(.2)
        await send(49,math.pi/2)
        await until(b,lambda m:m['roster'][0][11]>.1)
        assert alice.slide>0
        await send(0,math.pi/2)
        await asyncio.sleep(.84)
        assert not alice.slide and alice.cd and alice.x>1
        await send(0,w=3)
        await until(a,lambda m:m['roster'][0][10]==3)
        print('Sprint, slide, cooldown and sidearm sync OK')
        alice.x,alice.z,bob.x,bob.z=0,6,0,-1
        alice.vx=alice.vz=0
        await asyncio.sleep(.4)
        bob.shield=0
        await send(256,w=3)
        await send(0,w=3)
        await until(a,lambda m:m['events'])
        assert bob.hp==100
        print('Occlusion OK')
        room.left=.1
        await until(a,lambda m:m['phase']=='over')
        room.left=.1
        await until(a,lambda m:m['phase']=='play' and m['roster'][0][8]==0)
        players=[await join('join',room.code) for _ in range(6)]
        full,err=await join('join',room.code)
        assert err['t']=='error'
        await until(a,lambda m:len(m['roster'])==8)
        x,m1=await join('quick')
        y,m2=await join('quick')
        assert m1['code']==m2['code']!=room.code
        await until(x,lambda m:len(m['roster'])==2)
        await asyncio.gather(*(w.close() for w in [a,b,x,y,full]+[p[0] for p in players]))
        await asyncio.sleep(.1)
        assert not server.rooms
        print('Match reset, 8 players, public/private routing, room cleanup OK')

if __name__=='__main__':
    asyncio.run(test())
