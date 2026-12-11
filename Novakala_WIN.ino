// Novakala M1 v0.2.0 - ESP32 classic, GY-521 (MPU9250/MPU6500 lib), passive piezo
// Local experimental indicator, NOT a certified earthquake alarm.
// v0.1.2: batas merah bisa diatur (RED_STA), merah harus bertahan RED_HOLD_MS
//         (jadi kuning selalu muncul dulu), merah bisa turun lagi ke kuning,
//         pembacaan potensio tidak terlewat saat ada sampel yang hilang.
// v0.1.3: alat yang DIMIRINGKAN tidak dianggap getaran.
//         - acuan gravitasi mengikuti posisi baru secara perlahan (filter high-pass),
//         - gyroscope mendeteksi alat sedang diputar/dimiringkan -> acuan mengikuti cepat
//           dan alarm baru butuh getaran 2x lebih kuat selama itu.
// v0.1.4: ikut mengirim gyroscope (gx_dps, gy_dps, gz_dps) di akhir tiap baris CSV.
// v0.1.5: MIRING TIDAK PERNAH MEMICU ALARM. Putaran satu arah (dimiringkan) dibedakan dari
//         putaran bolak-balik (diguncang). Selama dimiringkan, sampel tidak dihitung sebagai getaran.
// v0.2.0: LAMPU & BUZZER MENGIKUTI PREDIKSI MODEL MACHINE LEARNING.
//         Laptop (Streamlit) memprediksi kelas dari data sensor lalu mengirim perintah lewat Serial:
//           "P0" = diam (hijau), "P1" = guncang_sedang (kuning), "P2" = guncang_kuat (merah).
//         Jika tidak ada perintah ML selama ML_TIMEOUT_MS (laptop terputus), alat otomatis
//         memakai aturan STA/LTA sebagai CADANGAN keselamatan.
//         Kolom "level" di CSV = level yang sedang menyalakan lampu (ML atau cadangan).
#include <Wire.h>
#include "MPU9250.h"
#include <math.h>
MPU9250 mpu;

constexpr int GREEN=26,YELLOW=27,RED=14,BUZZER=25,BUTTON=33,POT=34;
constexpr int NS=25, NL=250;
constexpr uint32_t PERIOD=20000;

// ---- ATUR DI SINI ----
constexpr float    RED_STA      = 8.0f;  // batas merah (m/s^2). Masih terlalu gampang merah? naikkan.
constexpr uint32_t RED_HOLD_MS  = 300;   // getaran kuat harus bertahan selama ini sebelum merah
constexpr uint32_t RED_MIN_MS   = 3000;  // merah minimal menyala selama ini sebelum boleh turun ke kuning
constexpr uint32_t ALARM_MIN_MS = 8000;  // alarm (kuning/merah) minimal selama ini sebelum kembali hijau
// ---- ANTI-MIRING ----
constexpr float    GYRO_TILT_DPS = 20.0f; // putaran > ini (derajat/detik) = alat sedang dimiringkan
constexpr float    TAU_DIAM_S    = 2.0f;  // acuan gravitasi menyesuaikan posisi baru dalam ±2 detik
constexpr float    TAU_MIRING_S  = 0.15f; // saat dimiringkan, acuan mengikuti cepat
constexpr uint32_t TILT_HOLD_MS  = 700;   // dianggap masih "dimiringkan" sampai sekian ms setelah putaran berhenti
constexpr float    GYRO_REV_DPS  = 15.0f; // putaran minimal untuk menghitung "balik arah"
constexpr uint32_t SHAKE_WIN_MS  = 1000;  // >=2 kali balik arah dalam 1 detik = diguncang, bukan dimiringkan
// ---- MACHINE LEARNING ----
constexpr uint32_t ML_TIMEOUT_MS = 2000;  // tanpa perintah ML selama ini -> pakai aturan cadangan
// ----------------------

float ring[NL]={}, sumS=0,sumL=0, bx=0,by=0,bz=0, gx0=0,gy0=0,gz0=0;
uint32_t tiltUntil=0, lastTiltMsg=0; bool wasTilting=false;
float pgx=0,pgy=0,pgz=0; uint32_t revT[4]={0,0,0,0}; int revI=0;
int pos=0,n=0,cal=0,level=0; bool fault=false, muted=false;
uint32_t nextUs=0,seq=0,missed=0,started=0,quietSince=0,buttonChanged=0,strongSince=0,redStarted=0;
bool rawButton=HIGH, stableButton=HIGH;
int lastTone=0; float sensitivity=0.5f, trigger=4, minAmp=1.95f;
// ---- status Machine Learning ----
int mlLevel=0, prevOut=0; uint32_t lastCmd=0; bool mlWas=false;
char cmdBuf[16]; int cmdLen=0;

bool mlActive(){ return lastCmd && millis()-lastCmd<ML_TIMEOUT_MS; }
int outLevel(){ return mlActive()?mlLevel:level; }   // level yang menyalakan lampu & buzzer

// Baca perintah dari laptop: "P0" / "P1" / "P2" diakhiri baris baru.
void readCommands(){
  while(Serial.available()){
    char c=Serial.read();
    if(c=='\n'||c=='\r'){
      if(cmdLen>=2 && cmdBuf[0]=='P' && cmdBuf[1]>='0' && cmdBuf[1]<='2'){ mlLevel=cmdBuf[1]-'0'; lastCmd=millis()|1; }
      cmdLen=0;
    } else if(cmdLen<(int)sizeof(cmdBuf)-1) cmdBuf[cmdLen++]=c;
  }
}

void sound(int hz){if(hz==lastTone)return; if(hz)tone(BUZZER,hz);else noTone(BUZZER);lastTone=hz;}

void outputs(){
  bool ready=cal>=NL && n>=NL && !fault;
  int L=outLevel();
  digitalWrite(GREEN,ready && L==0);
  digitalWrite(YELLOW,ready && L==1);
  digitalWrite(RED,fault ? ((millis()/250)%2) : (ready && L==2));
  sound(!ready||muted?0:L==2?2000:L==1 && (millis()/250)%2?1000:0);
}

void setup(){
 Serial.begin(115200);
 pinMode(GREEN,OUTPUT);
 pinMode(YELLOW,OUTPUT);
 pinMode(RED,OUTPUT);
 pinMode(BUZZER,OUTPUT);
 pinMode(BUTTON,INPUT_PULLUP);

 analogReadResolution(12);
 Wire.begin(21,22);
 Wire.setClock(400000);
 Wire.setTimeOut(20);
 MPU9250Setting setting;
 setting.accel_fs_sel = ACCEL_FS_SEL::A4G;
 if(!mpu.setup(0x68,setting,Wire)){fault=true;
 Serial.println("# ERROR MPU9250 not detected at 0x68");return;}
 Serial.println("# Keep sensor stationary for about 10 seconds; no alarm during warmup");
 Serial.println("seq,uptime_us,ax_ms2,ay_ms2,az_ms2,vibration_ms2,sta,lta,ratio,sensitivity_pct,level,ready,muted,missed,gx_dps,gy_dps,gz_dps");
 nextUs=micros()+PERIOD;
}

void loop(){
 if(fault){outputs();delay(10);return;}
 uint32_t now=millis();bool b=digitalRead(BUTTON);
 readCommands();
 bool ml=mlActive();
 if(ml!=mlWas){
   Serial.println(ml?"# INFO mode ML aktif - lampu & buzzer mengikuti prediksi model"
                    :"# INFO mode cadangan - tidak ada perintah ML, pakai aturan STA/LTA");
   mlWas=ml;
 }
 int o=outLevel();
 if(o==0 || o>prevOut) muted=false;          // suara aktif lagi saat level naik / kembali aman
 prevOut=o;
 if(b!=rawButton){rawButton=b;buttonChanged=now;}
 if(now-buttonChanged>=30 && stableButton!=rawButton){stableButton=rawButton;if(!stableButton && o>0)muted=true;}
 outputs();
 uint32_t us=micros();if((int32_t)(us-nextUs)<0)return;
 uint32_t skip=(us-nextUs)/PERIOD;missed+=skip;nextUs+=(skip+1)*PERIOD;
 uint32_t prevSeq=seq;seq+=skip+1;
 // Check the I2C link before reading. Fault is latched until restart.
 Wire.beginTransmission(0x68);if(Wire.endTransmission()!=0){fault=true;Serial.println("# ERROR sensor disconnected");return;}
 if(!mpu.update()){fault=true;Serial.println("# ERROR sensor read");return;}
 float x=mpu.getAccX()*9.80665f,y=mpu.getAccY()*9.80665f,z=mpu.getAccZ()*9.80665f;
 float gx=mpu.getGyroX(),gy=mpu.getGyroY(),gz=mpu.getGyroZ();   // derajat/detik
 if(!isfinite(x)||!isfinite(y)||!isfinite(z)){fault=true;Serial.println("# ERROR invalid sample");return;}
 float v=0,sta=0,lta=0,ratio=0;
 bool tilting=false;
 if(cal<NL){bx+=x;by+=y;bz+=z;gx0+=gx;gy0+=gy;gz0+=gz;cal++;
   if(cal==NL){bx/=NL;by/=NL;bz/=NL;gx0/=NL;gy0/=NL;gz0/=NL;}}
 else {
   // ---- Bedakan DIMIRINGKAN vs DIGUNCANG pakai gyroscope ----
   float rx=gx-gx0, ry=gy-gy0, rz=gz-gz0;
   float rot=sqrtf(rx*rx+ry*ry+rz*rz);
   if(rot>GYRO_REV_DPS){
     if(pgx*rx+pgy*ry+pgz*rz<0){revT[revI]=now;revI=(revI+1)%4;}   // arah putar berbalik
     pgx=rx;pgy=ry;pgz=rz;
   }
   int recentRev=0;for(int i=0;i<4;i++)if(revT[i] && now-revT[i]<SHAKE_WIN_MS)recentRev++;
   bool shaking=recentRev>=2;                                    // bolak-balik = guncangan
   if(rot>GYRO_TILT_DPS && !shaking)tiltUntil=now+TILT_HOLD_MS;  // satu arah = dimiringkan
   tilting=(int32_t)(tiltUntil-now)>0 && !shaking;
   if(tilting && !wasTilting && now-lastTiltMsg>2000){
     Serial.println("# INFO alat dimiringkan - tidak dihitung sebagai getaran");lastTiltMsg=now;}
   wasTilting=tilting;
   // Acuan gravitasi: ikut cepat saat dimiringkan, ikut perlahan saat diam (high-pass).
   float alpha=(PERIOD/1e6f)/(tilting?TAU_MIRING_S:TAU_DIAM_S);
   bx+=alpha*(x-bx);by+=alpha*(y-by);bz+=alpha*(z-bz);
   if(tilting){
     // Sedang dimiringkan: JANGAN masukkan ke perhitungan getaran.
     v=0;
     if(n>0){sta=fmaxf(0,sumS)/min(n,NS);lta=fmaxf(0,sumL)/n;ratio=sta/fmaxf(lta,0.05f);}
   } else {
     v=sqrtf((x-bx)*(x-bx)+(y-by)*(y-by)+(z-bz)*(z-bz));
     if(n>=NS)sumS-=ring[(pos+NL-NS)%NL];
     if(n>=NL)sumL-=ring[pos];
     ring[pos]=v;sumS+=v;sumL+=v;pos=(pos+1)%NL;if(n<NL)n++;
     sta=fmaxf(0,sumS)/min(n,NS);lta=fmaxf(0,sumL)/n;ratio=sta/fmaxf(lta,0.05f);
   }
   // Baca potensio tiap ~10 sampel, tetap jalan walau ada sampel yang terlewat.
   if(seq/10!=prevSeq/10){long total=0;for(int i=0;i<8;i++)total+=analogRead(POT);sensitivity=total/(8.0f*4095);trigger=6-4*sensitivity;minAmp=3.5f-3.1f*sensitivity;}
   if(n==NL){
     bool strong=sta>RED_STA;
     if(strong){if(!strongSince)strongSince=now;} else strongSince=0;
     bool redOK=strong && now-strongSince>=RED_HOLD_MS;

     // Hijau -> kuning: getaran sedang, ATAU getaran kuat yang baru mulai (kuning selalu muncul dulu).
     // Selama dimiringkan, alarm TIDAK boleh naik.
     if(!tilting && level==0 && ((ratio>trigger && sta>minAmp)||strong)){level=1;started=now;quietSince=0;}
     // Kuning -> merah: getaran kuat yang bertahan.
     if(!tilting && level==1 && redOK){level=2;redStarted=now;}
     // Merah -> kuning: getaran sudah jauh di bawah batas merah dan merah sudah menyala cukup lama.
     if(level==2 && sta<RED_STA*0.6f && now-redStarted>=RED_MIN_MS){level=1;}
     // Kuning -> hijau: benar-benar tenang. Never clear solely because LTA has adapted to sustained vibration.
     if(level==1){
       if(sta<minAmp*0.5f && ratio<1.5f){if(!quietSince)quietSince=now;if(now-started>=ALARM_MIN_MS && now-quietSince>=1000){level=0;quietSince=0;}}
       else quietSince=0;
     } else quietSince=0;
   }
 }
 outputs();
 bool calDone=cal>=NL;
 Serial.printf("%lu,%lu,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,%.1f,%d,%d,%d,%lu,%.2f,%.2f,%.2f\n",(unsigned long)seq,(unsigned long)us,x,y,z,v,sta,lta,ratio,sensitivity*100,outLevel(),(cal==NL && n==NL),muted,(unsigned long)missed,
               calDone?gx-gx0:0.0f,calDone?gy-gy0:0.0f,calDone?gz-gz0:0.0f);
}
