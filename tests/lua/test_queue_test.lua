-- Isolated AX mocks: no real application is accessed.
local root=debug.getinfo(1,"S").source:sub(2):match("^(.*)/tests/lua/[^/]+$")
local count=0
local function test(action,options)
  local presses,phase,callbacks,scans,lastObservation=0,nil,{},0,nil
  local selected
  local rid="11111111-1111-4111-8111-111111111111"
  local production=action=="delete_queue" or action=="stop_turn"
  local marker=production and "[CP:"..rid.."]" or "PANEL_CANCEL_TEST_123_DELETE"
  local function button(label,id,y)
    return {AXRole="AXButton",AXDescription=label,AXEnabled=not options.disabled,
      AXPosition={x=300,y=y or 0},AXSize={w=20,h=20},
      performAction=function(_,name) assert(name=="AXPress");presses=presses+1;selected=id;return true end}
  end
  local row={AXRole="AXGroup",AXChildren={{AXRole="AXStaticText",AXValue=options.missing and "other" or marker,AXDescription=options.transcript and "" or "Preview queued message 1: "..(options.missing and "other" or marker)},button("Delete queued message")}}
  if options.ambiguous then row.AXChildren[#row.AXChildren+1]=button("Delete queued message") end
  local window={AXRole="AXWindow",AXTitle="Test chat",AXChildren={row,button("Stop")}}
  if options.flat then
    local function preview(text,y)
      return {AXRole="AXGroup",AXDescription="Preview queued message 1: "..text,
        AXPosition={x=20,y=y},AXSize={w=250,h=24}}
    end
    window.AXChildren={preview(marker,0),preview("other",40),
      button("Delete queued message","target",0),button("Delete queued message","other",options.overlap and 0 or 40)}
  end
  if options.inputValue then window.AXChildren[#window.AXChildren+1]={AXRole="AXTextArea",AXValue=options.inputValue} end
  if production and not options.inputValue then window.AXChildren[#window.AXChildren+1]={AXRole="AXTextArea",AXValue=""} end
  if options.splitMarker then
    row.AXChildren[1]={AXRole="AXGroup",AXChildren={
      {AXRole="AXStaticText",AXValue="[CP:"..rid:sub(1,18)},
      {AXRole="AXStaticText",AXValue=rid:sub(19).."]"}}}
  end
  if options.twoStops then window.AXChildren[#window.AXChildren+1]=button("Stop") end
  local fake={task={new=function(executable,callback,args)
    assert(executable=="/usr/bin/python3" and args[2]=="--guard")
    if options.expectedIdentity then assert(args[#args]==options.expectedIdentity) end
    return {start=function()callback(options.guardFails and 1 or 0,options.guardFails and "state changed" or "OK\n","");return true end}
  end},timer={doAfter=function(_,fn)callbacks[#callbacks+1]=fn end},application={get=function()return {isFrontmost=function()return not options.background end}end},
    axuielement={applicationElement=function() scans=scans+1;return {AXFocusedWindow=(options.delayed and scans<3) and {AXChildren={}} or window,setAttributeValue=function()end}end}}
  local testChat="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
  local fakeIO={open=function(path,mode)
    assert(path==root.."/.local/test-chat-id" and mode=="r")
    if options.noConfig then return nil end
    return {read=function() return options.badConfig and "invalid" or testChat.."\n" end,close=function()end}
  end}
  local module=assert(loadfile(root.."/integrations/hammerspoon/queue_test.lua","t",
     setmetatable({hs=fake,io=fakeIO},{__index=_G})))()
  module.perform(action,{threadId=options.wrongThread and "wrong" or testChat,marker=marker,
    requestId=rid,operationId=rid,allowTitleGuard=options.titleGuard,title=options.wrongTitle and "Other chat" or "Test chat",guardArgs={root,"data","home",rid,rid},inspectOnly=options.inspectOnly,expiresAt=os.time()+(options.expired and -1 or 15)},function(value,_,observation)phase=value;lastObservation=observation end)
  while #callbacks>0 do table.remove(callbacks,1)() end
  if options.delayed then assert(scans==3) end
  assert(phase==(options.success and "verified_ui" or "failed"),tostring(phase))
  assert(presses==(options.success and not options.inspectOnly and 1 or 0),"Unexpected AXPress")
  if options.flat and options.success then assert(selected=="target") end
  if options.inputValue and options.inspectOnly then
    local w=lastObservation.windows[1]
    assert(w.composerTextLengths[1]==#options.inputValue)
    assert(w.composerContentLengths[1]==options.contentLength)
  end
  count=count+1
end
test("test_delete_queue",{success=true})
test("test_stop_turn",{success=true})
test("test_delete_queue",{success=true,inspectOnly=true})
test("test_delete_queue",{success=true,delayed=true})
test("test_delete_queue",{transcript=true})
for _,options in ipairs({{missing=true},{ambiguous=true},{disabled=true},{background=true},{expired=true},{wrongThread=true},{noConfig=true},{badConfig=true}})do test("test_delete_queue",options)end
test("test_stop_turn",{twoStops=true})
test("test_delete_queue",{success=true,inspectOnly=true,inputValue="\n",contentLength=0})
test("test_delete_queue",{success=true,inspectOnly=true,inputValue=" \t\r\n\194\160",contentLength=0})
test("test_delete_queue",{success=true,inspectOnly=true,inputValue=" x\n",contentLength=1})
test("test_delete_queue",{success=true,flat=true})
test("test_delete_queue",{flat=true,overlap=true})
test("delete_queue",{success=true,flat=true})
test("delete_queue",{guardFails=true,flat=true})
test("delete_queue",{wrongTitle=true})
test("stop_turn",{success=true})
test("stop_turn",{inputValue="draft"})
test("stop_turn",{success=true,missing=true,titleGuard=true,expectedIdentity="unique_title"})
test("stop_turn",{missing=true,titleGuard=true,guardFails=true,expectedIdentity="unique_title"})
test("stop_turn",{missing=true})
test("stop_turn",{success=true,splitMarker=true,expectedIdentity="marker"})
print("Queue cancellation mocks: "..count.." passed")
