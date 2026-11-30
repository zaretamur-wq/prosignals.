//+------------------------------------------------------------------+
//| ProSignals Multi-Market Scalper v1 - DEMO ONLY                    |
//| Research EA: M1/M5 momentum trigger + M15 bias, ATR stop, dynamic  |
//| exits. Requires a DEMO account; never intended for live execution.  |
//+------------------------------------------------------------------+
#property strict
#property version "1.00"
#include <Trade/Trade.mqh>
CTrade trade;

input string InpSymbols="XAUUSD,EURUSD,GBPUSD,USDJPY,AUDUSD";
input bool InpAllowOrders=true;
input double InpRiskPercent=0.50;
input double InpDailyLossLimitUSD=6.00;
input int InpMaxSpreadPoints=35;
input int InpFastEMA=9;
input int InpSlowEMA=21;
input int InpContextEMA=50;
input int InpATRPeriod=14;
input double InpStopATR=1.35;
input double InpTrailATR=1.00;
input double InpMinSignalATR=0.10;
input long InpMagic=261201;
input int InpTimerSeconds=5;

struct SymbolState
{
   string symbol;
   int fastM5;
   int slowM5;
   int contextM15;
   int atrM5;
   datetime lastM5Bar;
};
SymbolState states[];
double dayRealized=0.0;
int dayKey=0;
bool lossHalt=false;

int DateKey(datetime t)
{
   MqlDateTime d; TimeToStruct(t,d);
   return d.year*10000+d.mon*100+d.day;
}
void RefreshDaily()
{
   int k=DateKey(TimeCurrent());
   if(k!=dayKey){dayKey=k; dayRealized=0.0; lossHalt=false;}
}
bool BufferValue(int handle,int buffer,int shift,double &value)
{
   double a[];
   ArraySetAsSeries(a,true);
   if(handle==INVALID_HANDLE || CopyBuffer(handle,buffer,shift,1,a)!=1) return false;
   value=a[0];
   return MathIsValidNumber(value);
}
bool NewM5Bar(int i)
{
   datetime t=iTime(states[i].symbol,PERIOD_M5,0);
   if(t<=0 || t==states[i].lastM5Bar) return false;
   states[i].lastM5Bar=t;
   return true;
}
bool HasOurPosition(string symbol)
{
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket>0 && PositionGetString(POSITION_SYMBOL)==symbol &&
         PositionGetInteger(POSITION_MAGIC)==InpMagic) return true;
   }
   return false;
}
double CalcLots(string symbol,ENUM_ORDER_TYPE type,double entry,double sl)
{
   double risk=AccountInfoDouble(ACCOUNT_EQUITY)*InpRiskPercent/100.0;
   double loss=0;
   if(!OrderCalcProfit(type,symbol,1.0,entry,sl,loss) || loss>=0) return 0;
   double raw=risk/MathAbs(loss);
   double step=SymbolInfoDouble(symbol,SYMBOL_VOLUME_STEP);
   double minv=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MIN);
   double maxv=SymbolInfoDouble(symbol,SYMBOL_VOLUME_MAX);
   if(step<=0 || minv<=0) return 0;
   double lots=MathFloor(raw/step)*step;
   lots=MathMax(0.0,MathMin(maxv,lots));
   if(lots<minv) return 0; // never round risk upward to minimum lot
   return lots;
}
void ManagePosition(string symbol,double atr)
{
   if(!PositionSelect(symbol) || PositionGetInteger(POSITION_MAGIC)!=InpMagic) return;
   long type=PositionGetInteger(POSITION_TYPE);
   double sl=PositionGetDouble(POSITION_SL), tp=PositionGetDouble(POSITION_TP);
   double open=PositionGetDouble(POSITION_PRICE_OPEN);
   double bid=SymbolInfoDouble(symbol,SYMBOL_BID), ask=SymbolInfoDouble(symbol,SYMBOL_ASK);
   double price=(type==POSITION_TYPE_BUY?bid:ask);
   if(atr<=0 || price<=0) return;
   double trail=atr*InpTrailATR;
   double newSL=sl;
   if(type==POSITION_TYPE_BUY)
   {
      if(price-open>=atr*0.60) newSL=MathMax(sl,open+SymbolInfoDouble(symbol,SYMBOL_POINT)*2);
      if(price-open>trail) newSL=MathMax(newSL,price-trail);
      if(newSL>sl && newSL<bid) trade.PositionModify(symbol,newSL,tp);
   }
   else
   {
      if(open-price>=atr*0.60) newSL=(sl==0?open-SymbolInfoDouble(symbol,SYMBOL_POINT)*2:MathMin(sl,open-SymbolInfoDouble(symbol,SYMBOL_POINT)*2));
      if(open-price>trail) newSL=(newSL==0?price+trail:MathMin(newSL,price+trail));
      if((sl==0 || newSL<sl) && newSL>ask) trade.PositionModify(symbol,newSL,tp);
   }
}
void ScanSymbol(int i)
{
   string s=states[i].symbol;
   double atr,fast1,fast2,slow1,slow2,ctx;
   if(!BufferValue(states[i].atrM5,0,1,atr) || atr<=0) return;
   ManagePosition(s,atr);
   if(!InpAllowOrders || lossHalt || HasOurPosition(s)) return;
   if(!NewM5Bar(i)) return;
   double bid=SymbolInfoDouble(s,SYMBOL_BID), ask=SymbolInfoDouble(s,SYMBOL_ASK);
   double point=SymbolInfoDouble(s,SYMBOL_POINT);
   if(bid<=0 || ask<=0 || point<=0) return;
   if((ask-bid)/point>InpMaxSpreadPoints) return;
   if(!BufferValue(states[i].fastM5,0,1,fast1) ||
      !BufferValue(states[i].fastM5,0,2,fast2) ||
      !BufferValue(states[i].slowM5,0,1,slow1) ||
      !BufferValue(states[i].slowM5,0,2,slow2) ||
      !BufferValue(states[i].contextM15,0,1,ctx)) return;
   double c1=iClose(s,PERIOD_M5,1), c2=iClose(s,PERIOD_M5,2);
   if(c1<=0 || c2<=0) return;
   bool crossUp=(fast2<=slow2 && fast1>slow1 && c1>fast1 && c1-c2>=atr*InpMinSignalATR);
   bool crossDn=(fast2>=slow2 && fast1<slow1 && c1<fast1 && c2-c1>=atr*InpMinSignalATR);
   bool longBias=(c1>ctx), shortBias=(c1<ctx);
   if(crossUp && longBias)
   {
      double entry=ask, sl=entry-atr*InpStopATR;
      double lots=CalcLots(s,ORDER_TYPE_BUY,entry,sl);
      if(lots>0) trade.Buy(lots,s,0,sl,0,"PS M5 momentum buy");
   }
   else if(crossDn && shortBias)
   {
      double entry=bid, sl=entry+atr*InpStopATR;
      double lots=CalcLots(s,ORDER_TYPE_SELL,entry,sl);
      if(lots>0) trade.Sell(lots,s,0,sl,0,"PS M5 momentum sell");
   }
}
void OnTimer()
{
   RefreshDaily();
   // Read today's closed deals to calculate daily realized P/L and loss halt.
   dayRealized=0.0;
   if(HistorySelect((datetime)(TimeCurrent()-86400),TimeCurrent()))
   {
      int total=HistoryDealsTotal();
      for(int j=0;j<total;j++)
      {
         ulong deal=HistoryDealGetTicket(j);
         if(deal==0) continue;
         if(HistoryDealGetInteger(deal,DEAL_MAGIC)!=InpMagic) continue;
         if((int)HistoryDealGetInteger(deal,DEAL_ENTRY)!=DEAL_ENTRY_OUT &&
            (int)HistoryDealGetInteger(deal,DEAL_ENTRY)!=DEAL_ENTRY_OUT_BY) continue;
         datetime dt=(datetime)HistoryDealGetInteger(deal,DEAL_TIME);
         if(DateKey(dt)!=dayKey) continue;
         dayRealized+=HistoryDealGetDouble(deal,DEAL_PROFIT)+HistoryDealGetDouble(deal,DEAL_SWAP)+HistoryDealGetDouble(deal,DEAL_COMMISSION);
      }
   }
   if(dayRealized<=-InpDailyLossLimitUSD) lossHalt=true;
   for(int i=0;i<ArraySize(states);i++) ScanSymbol(i);
   Comment("ProSignals Scalper DEMO | Realized today: $",DoubleToString(dayRealized,2),
           " | Loss halt: ",(lossHalt?"ON":"OFF"));
}
int OnInit()
{
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE)!=ACCOUNT_TRADE_MODE_DEMO)
   {
      Print("SAFETY BLOCK: EA can only initialize on a DEMO account.");
      return INIT_FAILED;
   }
   if(InpRiskPercent<=0 || InpRiskPercent>3 || InpDailyLossLimitUSD<=0 ||
      InpStopATR<=0 || InpTrailATR<=0) return INIT_PARAMETERS_INCORRECT;
   string raw[]; int n=StringSplit(InpSymbols,',',raw);
   if(n<1) return INIT_PARAMETERS_INCORRECT;
   ArrayResize(states,n);
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(15);
   for(int i=0;i<n;i++)
   {
      string s=raw[i]; StringTrimLeft(s); StringTrimRight(s);
      if(s=="") continue;
      states[i].symbol=s;
      if(!SymbolSelect(s,true)) { Print("Symbol unavailable: ",s); continue; }
      states[i].fastM5=iMA(s,PERIOD_M5,InpFastEMA,0,MODE_EMA,PRICE_CLOSE);
      states[i].slowM5=iMA(s,PERIOD_M5,InpSlowEMA,0,MODE_EMA,PRICE_CLOSE);
      states[i].contextM15=iMA(s,PERIOD_M15,InpContextEMA,0,MODE_EMA,PRICE_CLOSE);
      states[i].atrM5=iATR(s,PERIOD_M5,InpATRPeriod);
      if(states[i].fastM5==INVALID_HANDLE || states[i].slowM5==INVALID_HANDLE ||
         states[i].contextM15==INVALID_HANDLE || states[i].atrM5==INVALID_HANDLE)
      {
         Print("Indicator setup failed for ",s);
      }
      states[i].lastM5Bar=0;
   }
   RefreshDaily();
   EventSetTimer(MathMax(1,InpTimerSeconds));
   Print("Initialized multi-symbol demo scalper. Confirm broker symbol suffixes and enable Algo Trading.");
   return INIT_SUCCEEDED;
}
void OnDeinit(const int reason)
{
   EventKillTimer();
   for(int i=0;i<ArraySize(states);i++)
   {
      if(states[i].fastM5!=INVALID_HANDLE) IndicatorRelease(states[i].fastM5);
      if(states[i].slowM5!=INVALID_HANDLE) IndicatorRelease(states[i].slowM5);
      if(states[i].contextM15!=INVALID_HANDLE) IndicatorRelease(states[i].contextM15);
      if(states[i].atrM5!=INVALID_HANDLE) IndicatorRelease(states[i].atrM5);
   }
   Comment("");
}
