//+------------------------------------------------------------------+
//| ProSignals Multi-Market Scalper v1.02 - DEMO ONLY                 |
//| XM-friendly symbol resolver | M5 momentum trigger | M15 EMA context |
//| ATR stops, break-even/trailing, capped risk sizing, daily loss halt |
//+------------------------------------------------------------------+
#property strict
#property version "1.02"
#include <Trade/Trade.mqh>
CTrade trade;
input string InpSymbols="XAUUSD,EURUSD,GBPUSD,USDJPY,AUDUSD";
input string InpGoldAlias="GOLD";
input bool InpAllowOrders=true;
input double InpRiskPercent=0.50;
input double InpMaxRiskUSDPerTrade=2.00; // HARD dollar risk cap
input double InpMaxLotsPerTrade=0.10;     // HARD volume cap
input double InpDailyLossLimitUSD=6.00;
input int InpMaxSpreadPoints=35;
input int InpFastEMA=9;
input int InpSlowEMA=21;
input int InpContextEMA=50;
input int InpATRPeriod=14;
input double InpStopATR=1.35;
input double InpBreakEvenATR=0.60;
input double InpTrailATR=1.00;
input double InpMinSignalATR=0.10;
input long InpMagic=261201;
input int InpTimerSeconds=5;
struct SymbolState { string symbol; int fastM5,slowM5,contextM15,atrM5; datetime lastM5Bar; };
SymbolState states[];
double dayRealized=0.0;
datetime dayStart=0;
int dayKey=0;
bool lossHalt=false;
int DateKey(datetime t){ MqlDateTime d; TimeToStruct(t,d); return d.year*10000+d.mon*100+d.day; }
datetime Midnight(datetime t){ MqlDateTime d; TimeToStruct(t,d); d.hour=0; d.min=0; d.sec=0; return StructToTime(d); }
void RefreshDay(){ int k=DateKey(TimeCurrent()); if(k!=dayKey){ dayKey=k; dayStart=Midnight(TimeCurrent()); dayRealized=0.0; lossHalt=false; Print("New trading day reset. Daily loss halt cleared."); } }
string ResolveSymbol(string base)
{
 StringTrimLeft(base); StringTrimRight(base); if(base=="") return "";
 if(SymbolSelect(base,true)) return base;
 string upperBase=base; StringToUpper(upperBase); string gold=InpGoldAlias; StringToUpper(gold);
 int total=SymbolsTotal(false); string best="";
 for(int i=0;i<total;i++){
  string candidate=SymbolName(i,false); string upperCandidate=candidate; StringToUpper(upperCandidate);
  if(StringFind(upperCandidate,upperBase)==0 && (best=="" || StringLen(candidate)<StringLen(best))) best=candidate;
  if(upperBase=="XAUUSD" && gold!="" && StringFind(upperCandidate,gold)==0 && (best=="" || StringLen(candidate)<StringLen(best))) best=candidate;
 }
 if(best!="" && SymbolSelect(best,true)){ Print("Symbol resolved: ",base," -> ",best); return best; }
 Print("Could not resolve broker symbol for ",base,"; add exact Market Watch name to InpSymbols.");
 return "";
}
bool BufferValue(int handle,int buffer,int shift,double &value){ double a[]; ArraySetAsSeries(a,true); if(handle==INVALID_HANDLE || CopyBuffer(handle,buffer,shift,1,a)!=1) return false; value=a[0]; return MathIsValidNumber(value); }
bool NewM5Bar(int i){ datetime t=iTime(states[i].symbol,PERIOD_M5,0); if(t<=0 || t==states[i].lastM5Bar) return false; states[i].lastM5Bar=t; return true; }
bool HasOurPosition(string symbol){ for(int i=PositionsTotal()-1;i>=0;i--){ ulong ticket=PositionGetTicket(i); if(ticket>0 && PositionGetString(POSITION_SYMBOL)==symbol && PositionGetInteger(POSITION_MAGIC)==InpMagic) return true; } return false; }
int VolumeDigits(double step){ int d=0; while(d<8 && MathAbs(step-NormalizeDouble(step,d))>1e-8) d++; return d; }
double CalcLots(string symbol,ENUM_ORDER_TYPE type,double entry,double sl)
{
 double equityRisk=AccountInfoDouble(ACCOUNT_EQUITY)*InpRiskPercent/100.0;
 double risk=MathMin(equityRisk,InpMaxRiskUSDPerTrade),loss1Lot=0.0;
 if(risk<=0 || InpMaxRiskUSDPerTrade<=0 || InpMaxLotsPerTrade<=0) return 0.0;
 if(!OrderCalcProfit(type,symbol,1.0,entry,sl,loss1Lot) || loss1Lot>=0) return 0.0;
 double step=SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP),minv=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN),maxv=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MAX);
 if(step<=0 || minv<=0 || maxv<=0) return 0.0;
 double allowedMax=MathMin(maxv,InpMaxLotsPerTrade);
 double lots=MathFloor((risk/MathAbs(loss1Lot))/step)*step;
 lots=MathMin(allowedMax,lots);
 if(lots<minv) return 0.0; // never round up to minimum lot
 lots=NormalizeDouble(lots,VolumeDigits(step));
 // Final safety check after volume-step normalization: refuse if calculated risk exceeds budget.
 double finalLoss=0.0;
 if(!OrderCalcProfit(type,symbol,lots,entry,sl,finalLoss) || finalLoss>=0 || MathAbs(finalLoss)>risk+0.01) return 0.0;
 Print("Risk sizing ",symbol," lots=",DoubleToString(lots,VolumeDigits(step))," estimatedSLRisk=$",DoubleToString(MathAbs(finalLoss),2)," cap=$",DoubleToString(risk,2));
 return lots;
}
double CurrentFloatingPL(){ double pl=0.0; for(int i=PositionsTotal()-1;i>=0;i--){ ulong ticket=PositionGetTicket(i); if(ticket>0 && PositionGetInteger(POSITION_MAGIC)==InpMagic) pl+=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP); } return pl; }
void UpdateDailyPL()
{
 dayRealized=0.0;
 if(HistorySelect(dayStart,TimeCurrent())){ int total=HistoryDealsTotal(); for(int j=0;j<total;j++){ ulong deal=HistoryDealGetTicket(j); if(deal==0 || HistoryDealGetInteger(deal,DEAL_MAGIC)!=InpMagic) continue; dayRealized+=HistoryDealGetDouble(deal,DEAL_PROFIT)+HistoryDealGetDouble(deal,DEAL_SWAP)+HistoryDealGetDouble(deal,DEAL_COMMISSION); } }
 if(dayRealized+CurrentFloatingPL()<=-InpDailyLossLimitUSD) lossHalt=true;
}
void ManagePosition(string symbol,double atr)
{
 if(!PositionSelect(symbol) || PositionGetInteger(POSITION_MAGIC)!=InpMagic || atr<=0) return;
 long type=PositionGetInteger(POSITION_TYPE); double sl=PositionGetDouble(POSITION_SL),tp=PositionGetDouble(POSITION_TP),open=PositionGetDouble(POSITION_PRICE_OPEN);
 double bid=SymbolInfoDouble(symbol,SYMBOL_BID),ask=SymbolInfoDouble(symbol,SYMBOL_ASK),point=SymbolInfoDouble(symbol,SYMBOL_POINT),price=(type==POSITION_TYPE_BUY?bid:ask);
 if(point<=0 || price<=0) return; double newSL=sl; int digits=(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);
 double minDist=(double)SymbolInfoInteger(symbol,SYMBOL_TRADE_STOPS_LEVEL)*point;
 if(type==POSITION_TYPE_BUY){
  if(price-open>=atr*InpBreakEvenATR) newSL=MathMax(newSL,open+2*point);
  if(price-open>=atr*InpTrailATR) newSL=MathMax(newSL,price-atr*InpTrailATR);
  newSL=NormalizeDouble(newSL,digits);
  if(newSL>sl && newSL<bid-minDist && !trade.PositionModify(symbol,newSL,tp)) Print("Trail modify failed ",symbol,": ",trade.ResultRetcodeDescription());
 } else if(type==POSITION_TYPE_SELL){
  if(open-price>=atr*InpBreakEvenATR) newSL=(sl==0?open-2*point:MathMin(sl,open-2*point));
  if(open-price>=atr*InpTrailATR) newSL=(newSL==0?price+atr*InpTrailATR:MathMin(newSL,price+atr*InpTrailATR));
  newSL=NormalizeDouble(newSL,digits);
  if((sl==0 || newSL<sl) && newSL>ask+minDist && !trade.PositionModify(symbol,newSL,tp)) Print("Trail modify failed ",symbol,": ",trade.ResultRetcodeDescription());
 }
}
void ScanSymbol(int i)
{
 string s=states[i].symbol; if(s=="") return;
 double atr,fast1,fast2,slow1,slow2,ctx;
 if(!BufferValue(states[i].atrM5,0,1,atr) || atr<=0) return;
 ManagePosition(s,atr);
 if(!InpAllowOrders || lossHalt || HasOurPosition(s) || !NewM5Bar(i)) return;
 double bid=SymbolInfoDouble(s,SYMBOL_BID),ask=SymbolInfoDouble(s,SYMBOL_ASK),point=SymbolInfoDouble(s,SYMBOL_POINT);
 if(bid<=0 || ask<=0 || point<=0 || (ask-bid)/point>InpMaxSpreadPoints) return;
 if(!BufferValue(states[i].fastM5,0,1,fast1) || !BufferValue(states[i].fastM5,0,2,fast2) ||
    !BufferValue(states[i].slowM5,0,1,slow1) || !BufferValue(states[i].slowM5,0,2,slow2) ||
    !BufferValue(states[i].contextM15,0,1,ctx)) return;
 double c1=iClose(s,PERIOD_M5,1),c2=iClose(s,PERIOD_M5,2); if(c1<=0 || c2<=0) return;
 bool crossUp=(fast2<=slow2 && fast1>slow1 && c1>fast1 && c1-c2>=atr*InpMinSignalATR);
 bool crossDn=(fast2>=slow2 && fast1<slow1 && c1<fast1 && c2-c1>=atr*InpMinSignalATR);
 bool longBias=(c1>ctx),shortBias=(c1<ctx); int digits=(int)SymbolInfoInteger(s,SYMBOL_DIGITS);
 double stopDist=MathMax(atr*InpStopATR,(double)SymbolInfoInteger(s,SYMBOL_TRADE_STOPS_LEVEL)*point+2*point);
 if(crossUp && longBias){ double entry=ask,sl=NormalizeDouble(entry-stopDist,digits),lots=CalcLots(s,ORDER_TYPE_BUY,entry,sl); if(lots>0 && !trade.Buy(lots,s,0,sl,0,"PS M5 momentum buy")) Print("BUY failed ",s,": ",trade.ResultRetcodeDescription()); }
 else if(crossDn && shortBias){ double entry=bid,sl=NormalizeDouble(entry+stopDist,digits),lots=CalcLots(s,ORDER_TYPE_SELL,entry,sl); if(lots>0 && !trade.Sell(lots,s,0,sl,0,"PS M5 momentum sell")) Print("SELL failed ",s,": ",trade.ResultRetcodeDescription()); }
}
int OnInit()
{
 if(AccountInfoInteger(ACCOUNT_TRADE_MODE)!=ACCOUNT_TRADE_MODE_DEMO){ Print("SAFETY BLOCK: ProSignals Scalper is DEMO-ONLY; live account rejected."); return INIT_FAILED; }
 if(InpRiskPercent<=0 || InpRiskPercent>3 || InpMaxRiskUSDPerTrade<=0 || InpMaxLotsPerTrade<=0 || InpDailyLossLimitUSD<=0 || InpStopATR<=0 || InpTrailATR<=0 || InpBreakEvenATR<0) return INIT_PARAMETERS_INCORRECT;
 string raw[]; int n=StringSplit(InpSymbols,',',raw); if(n<1) return INIT_PARAMETERS_INCORRECT;
 ArrayResize(states,n); trade.SetExpertMagicNumber(InpMagic); trade.SetDeviationInPoints(15); trade.SetAsyncMode(false);
 for(int i=0;i<n;i++){
  states[i].symbol=ResolveSymbol(raw[i]); states[i].fastM5=INVALID_HANDLE; states[i].slowM5=INVALID_HANDLE; states[i].contextM15=INVALID_HANDLE; states[i].atrM5=INVALID_HANDLE; states[i].lastM5Bar=0;
  string s=states[i].symbol; if(s=="") continue;
  states[i].fastM5=iMA(s,PERIOD_M5,InpFastEMA,0,MODE_EMA,PRICE_CLOSE); states[i].slowM5=iMA(s,PERIOD_M5,InpSlowEMA,0,MODE_EMA,PRICE_CLOSE);
  states[i].contextM15=iMA(s,PERIOD_M15,InpContextEMA,0,MODE_EMA,PRICE_CLOSE); states[i].atrM5=iATR(s,PERIOD_M5,InpATRPeriod);
  if(states[i].fastM5==INVALID_HANDLE || states[i].slowM5==INVALID_HANDLE || states[i].contextM15==INVALID_HANDLE || states[i].atrM5==INVALID_HANDLE){ Print("Indicator initialization failed for ",s); states[i].symbol=""; continue; }
  states[i].lastM5Bar=iTime(s,PERIOD_M5,0);
 }
 RefreshDay(); EventSetTimer(MathMax(1,InpTimerSeconds));
 Print("ProSignals Scalper initialized in DEMO mode. Check symbol-resolution messages in Experts log. Risk cap/trade=$",DoubleToString(InpMaxRiskUSDPerTrade,2)," | lot cap=",DoubleToString(InpMaxLotsPerTrade,2));
 return INIT_SUCCEEDED;
}
void OnTimer(){ RefreshDay(); UpdateDailyPL(); for(int i=0;i<ArraySize(states);i++) ScanSymbol(i); Comment("ProSignals Scalper DEMO | Realized: $",DoubleToString(dayRealized,2)," | Floating: $",DoubleToString(CurrentFloatingPL(),2)," | Daily halt: ",(lossHalt?"ON":"OFF")); }
void OnDeinit(const int reason){ EventKillTimer(); for(int i=0;i<ArraySize(states);i++){ if(states[i].fastM5!=INVALID_HANDLE) IndicatorRelease(states[i].fastM5); if(states[i].slowM5!=INVALID_HANDLE) IndicatorRelease(states[i].slowM5); if(states[i].contextM15!=INVALID_HANDLE) IndicatorRelease(states[i].contextM15); if(states[i].atrM5!=INVALID_HANDLE) IndicatorRelease(states[i].atrM5); } Comment(""); }
