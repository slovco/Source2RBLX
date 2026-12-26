--!native
local AssetService = game:GetService("AssetService")
local ChangeHistoryService = game:GetService("ChangeHistoryService")
local EncodingService = game:GetService("EncodingService")
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local Selection = game:GetService("Selection")
local StudioService = game:GetService("StudioService")

local CACHE_KEY = "Source2RBX_uploads"
local PAGE_SIZE = 12
local UPLOAD_WORKERS = 4

local Bundle = nil
local Busy = false
local Cancelled = false
local Blocked = {Textures = {}, Models = {}}
local Checked = {Textures = {}, Models = {}}
local CurrentTab = "Textures"
local CurrentPage = 1
local PageObjects = {}
local Options = {Collision = true, Water = true, Lights = true, Spawns = true}

-- bundle reading

local function open_files(files)
	local parts = {}
	local count, ident
	for _, file in files do
		local data = buffer.fromstring(file:GetBinaryContents())
		if buffer.len(data) < 40 or buffer.readstring(data, 0, 4) ~= "S2RB" then
			error(file.Name .. " is not a Source2RBX bundle", 0)
		end
		if buffer.readu32(data, 4) ~= 2 then
			error("This bundle is from another version. Export the map again", 0)
		end
		local id = buffer.readstring(data, 16, 16)
		if ident and ident ~= id then
			error("These files belong to different exports", 0)
		end
		ident = id
		count = buffer.readu32(data, 12)
		parts[buffer.readu32(data, 8) + 1] = data
	end
	for i = 1, count do
		if not parts[i] then
			error("Part " .. i .. " of " .. count .. " is missing. Select all parts together", 0)
		end
	end

	local packed = buffer.readu32(parts[1], 32)
	local head = buffer.create(packed)
	buffer.copy(head, 0, parts[1], 40, packed)
	local text = EncodingService:DecompressBuffer(head, Enum.CompressionAlgorithm.Zstd)
	return {
		Parts = parts,
		Meta = HttpService:JSONDecode(buffer.tostring(text)),
	}
end

local function read_blob(index)
	local row = Bundle.Meta.blobs[index + 1]
	local source = Bundle.Parts[row[1] + 1]
	local packed = buffer.create(row[3])
	buffer.copy(packed, 0, source, 40 + buffer.readu32(source, 32) + row[2], row[3])
	return EncodingService:DecompressBuffer(packed, Enum.CompressionAlgorithm.Zstd), row[5]
end

local function make_image(texture)
	local pixels, hash = read_blob(texture.blob)
	local image = AssetService:CreateEditableImage({Size = Vector2.new(texture.w, texture.h)})
	if not image then
		error("Studio ran out of image memory", 0)
	end
	image:WritePixelsBuffer(Vector2.zero, image.Size, pixels)
	return image, hash
end

local function make_mesh(info)
	local data, hash = read_blob(info.blob)
	local mesh = AssetService:CreateEditableMesh()
	if not mesh then
		error("Studio ran out of mesh memory", 0)
	end
	local verts, tris = buffer.readu32(data, 0), buffer.readu32(data, 4)
	local at_normal = 8 + verts * 12
	local at_uv = at_normal + verts * 12
	local at_index = at_uv + verts * 8
	local positions, normals, uvs = table.create(verts), table.create(verts), table.create(verts)
	for i = 0, verts - 1 do
		local p, n, t = 8 + i * 12, at_normal + i * 12, at_uv + i * 8
		positions[i + 1] = Vector3.new(buffer.readf32(data, p), buffer.readf32(data, p + 4), buffer.readf32(data, p + 8))
		normals[i + 1] = Vector3.new(buffer.readf32(data, n), buffer.readf32(data, n + 4), buffer.readf32(data, n + 8))
		uvs[i + 1] = Vector2.new(buffer.readf32(data, t), buffer.readf32(data, t + 4))
	end
	local vertex_ids = mesh:BatchAdd(Enum.MeshAttribute.Vertex, positions)
	local normal_ids = mesh:BatchAdd(Enum.MeshAttribute.Normal, normals)
	local uv_ids = mesh:BatchAdd(Enum.MeshAttribute.UV, uvs)
	local faces, face_normals, face_uvs = table.create(tris), table.create(tris), table.create(tris)
	for i = 0, tris - 1 do
		local at = at_index + i * 12
		local a, b, c = buffer.readu32(data, at) + 1, buffer.readu32(data, at + 4) + 1, buffer.readu32(data, at + 8) + 1
		faces[i + 1] = {vertex_ids[a], vertex_ids[b], vertex_ids[c]}
		face_normals[i + 1] = {normal_ids[a], normal_ids[b], normal_ids[c]}
		face_uvs[i + 1] = {uv_ids[a], uv_ids[b], uv_ids[c]}
	end
	local face_ids = mesh:BatchAdd(Enum.MeshAttribute.Face, faces)
	mesh:BatchSetFaceAttributes(face_ids, face_normals)
	mesh:BatchSetFaceAttributes(face_ids, face_uvs)
	return mesh, hash
end

-- window

local ToolbarButton = plugin:CreateToolbar("Source2RBX"):CreateButton(
	"Source2RBX", "Import a Source map", "rbxasset://textures/ui/GuiImagePlaceholder.png", "Source Maps")
ToolbarButton.ClickableWhenViewportHidden = true

local Widget = plugin:CreateDockWidgetPluginGuiAsync("Source2RBX",
	DockWidgetPluginGuiInfo.new(Enum.InitialDockState.Left, false, false, 360, 700, 300, 400))
Widget.Title = "Source Map Importer"
Widget.Name = "Source2RBX"

local BLUE, RED, GREEN = Color3.fromRGB(45, 100, 235), Color3.fromRGB(200, 60, 60), Color3.fromRGB(60, 150, 90)
local BACK, PANEL, FIELD = Color3.fromRGB(38, 40, 46), Color3.fromRGB(50, 53, 60), Color3.fromRGB(66, 70, 80)

local function new(class, props, parent)
	local object = Instance.new(class)
	for name, value in props do
		object[name] = value
	end
	object.Parent = parent
	return object
end

local function label(text, order, parent, height)
	return new("TextLabel", {
		Text = text, LayoutOrder = order, BackgroundTransparency = 1, Size = UDim2.new(1, 0, 0, height or 18),
		TextColor3 = Color3.new(1, 1, 1), Font = Enum.Font.SourceSans, TextSize = 16,
		TextXAlignment = Enum.TextXAlignment.Left, TextWrapped = true,
	}, parent)
end

local function button(text, order, parent, color, size)
	local object = new("TextButton", {
		Text = text, LayoutOrder = order, BackgroundColor3 = color or FIELD, Size = size or UDim2.new(1, 0, 0, 30),
		TextColor3 = Color3.new(1, 1, 1), Font = Enum.Font.SourceSansSemibold, TextSize = 16, BorderSizePixel = 0,
	}, parent)
	new("UICorner", {CornerRadius = UDim.new(0, 4)}, object)
	return object
end

local function row(order, parent, height)
	local frame = new("Frame", {LayoutOrder = order, BackgroundTransparency = 1, Size = UDim2.new(1, 0, 0, height or 30)}, parent)
	new("UIListLayout", {
		FillDirection = Enum.FillDirection.Horizontal, Padding = UDim.new(0, 6), SortOrder = Enum.SortOrder.LayoutOrder,
		HorizontalFlex = Enum.UIFlexAlignment.Fill,
	}, frame)
	return frame
end

local Root = new("ScrollingFrame", {
	Size = UDim2.fromScale(1, 1), BackgroundColor3 = BACK, BorderSizePixel = 0, ScrollBarThickness = 6,
	CanvasSize = UDim2.new(), AutomaticCanvasSize = Enum.AutomaticSize.Y,
}, Widget)
new("UIListLayout", {Padding = UDim.new(0, 6), SortOrder = Enum.SortOrder.LayoutOrder}, Root)
new("UIPadding", {
	PaddingLeft = UDim.new(0, 10), PaddingRight = UDim.new(0, 14), PaddingTop = UDim.new(0, 10), PaddingBottom = UDim.new(0, 10),
}, Root)

local OpenButton = button("Choose bundle (.s2r)", 1, Root, BLUE)
local InfoLabel = label("Make a bundle with the desktop exporter first.", 2, Root, 36)

local ReviewTitle = label("Review: click anything that breaks Roblox rules to leave it out", 3, Root, 36)
local TabRow = row(4, Root)
local TexturesTab = button("Textures", 1, TabRow)
local ModelsTab = button("Models", 2, TabRow)
local GridFrame = new("Frame", {
	LayoutOrder = 5, BackgroundColor3 = PANEL, BorderSizePixel = 0, Size = UDim2.new(1, 0, 0, 0), AutomaticSize = Enum.AutomaticSize.Y,
}, Root)
new("UIGridLayout", {CellSize = UDim2.new(1 / 3, -6, 0, 118), CellPadding = UDim2.fromOffset(6, 6), SortOrder = Enum.SortOrder.LayoutOrder}, GridFrame)
new("UIPadding", {PaddingLeft = UDim.new(0, 4), PaddingTop = UDim.new(0, 4), PaddingBottom = UDim.new(0, 4)}, GridFrame)
local PageRow = row(6, Root)
local BackButton = button("Back", 1, PageRow)
local CheckButton = button("Page is OK, next", 2, PageRow, GREEN)
local PageLabel = label("", 7, Root)

local OptionRow = row(8, Root)
local GroupBox = new("TextBox", {
	LayoutOrder = 9, Size = UDim2.new(1, 0, 0, 28), BackgroundColor3 = FIELD, BorderSizePixel = 0, Text = "",
	PlaceholderText = "Group ID (empty uploads to your account)", TextColor3 = Color3.new(1, 1, 1),
	PlaceholderColor3 = Color3.fromRGB(170, 170, 170), Font = Enum.Font.SourceSans, TextSize = 16, ClearTextOnFocus = false,
}, Root)
local PreviewButton = button("Preview (no upload, not saved)", 10, Root)
local ImportButton = button("Upload and import", 11, Root, BLUE)
local CancelButton = button("Cancel", 12, Root, RED)
local BarBack = new("Frame", {LayoutOrder = 13, Size = UDim2.new(1, 0, 0, 8), BackgroundColor3 = FIELD, BorderSizePixel = 0}, Root)
local Bar = new("Frame", {Size = UDim2.fromScale(0, 1), BackgroundColor3 = BLUE, BorderSizePixel = 0}, BarBack)
local ErrorLabel = label("", 16, Root, 0)
ErrorLabel.AutomaticSize = Enum.AutomaticSize.Y
ErrorLabel.BackgroundTransparency = 0
ErrorLabel.BackgroundColor3 = RED
ErrorLabel.LayoutOrder = 0
ErrorLabel.Visible = false
local StatusLabel = label("", 14, Root, 20)
local LogLabel = label("", 15, Root, 0)
LogLabel.AutomaticSize = Enum.AutomaticSize.Y
LogLabel.TextSize = 14
LogLabel.TextYAlignment = Enum.TextYAlignment.Top
CancelButton.Visible = false

local LogLines = {}

local function log(text)
	table.insert(LogLines, text)
	if #LogLines > 40 then
		table.remove(LogLines, 1)
	end
	LogLabel.Text = table.concat(LogLines, "\n")
end

local function progress(text, done, total)
	StatusLabel.Text = text .. " " .. done .. " / " .. total
	Bar.Size = UDim2.fromScale(if total > 0 then math.clamp(done / total, 0, 1) else 0, 1)
end

-- review

local function review_rows(tab)
	return if tab == "Textures" then Bundle.Meta.textures else Bundle.Meta.models
end

local function page_count(tab)
	return math.ceil(#review_rows(tab) / PAGE_SIZE)
end

local function review_left()
	local left = 0
	for _, tab in {"Textures", "Models"} do
		for page = 1, page_count(tab) do
			if not Checked[tab][page] then
				left += 1
			end
		end
	end
	return left
end

local function refresh_buttons()
	local ready = Bundle ~= nil and not Busy
	local left = if Bundle then review_left() else 0
	for _, object in {ReviewTitle, TabRow, GridFrame, PageRow, PageLabel, OptionRow, GroupBox, PreviewButton, ImportButton} do
		object.Visible = ready
	end
	OpenButton.Visible = not Busy
	CancelButton.Visible = Busy
	BarBack.Visible = Busy
	StatusLabel.Visible = Busy
	ImportButton.Text = if left > 0 then "Review " .. left .. " more page(s) to upload" else "Upload and import"
	ImportButton.BackgroundColor3 = if left > 0 then FIELD else BLUE
	TexturesTab.BackgroundColor3 = if CurrentTab == "Textures" then BLUE else FIELD
	ModelsTab.BackgroundColor3 = if CurrentTab == "Models" then BLUE else FIELD
end

local function clear_page()
	for _, child in GridFrame:GetChildren() do
		if child:IsA("GuiButton") then
			child:Destroy()
		end
	end
	for _, object in PageObjects do
		object:Destroy()
	end
	table.clear(PageObjects)
end

local function show_model(card, info)
	local view = new("ViewportFrame", {
		Size = UDim2.new(1, 0, 1, -20), BackgroundColor3 = Color3.fromRGB(90, 95, 105), BorderSizePixel = 0,
		Ambient = Color3.fromRGB(180, 180, 180), LightDirection = Vector3.new(-1, -2, -1),
	}, card)
	local model = Instance.new("Model")
	for _, piece in info.parts do
		local mesh = make_mesh(Bundle.Meta.meshes[piece[1] + 1])
		table.insert(PageObjects, mesh)
		local part = AssetService:CreateMeshPartAsync(Content.fromObject(mesh), {CollisionFidelity = Enum.CollisionFidelity.Box})
		local material = Bundle.Meta.materials[piece[2] + 1]
		if material.texture then
			local image = make_image(Bundle.Meta.textures[material.texture + 1])
			table.insert(PageObjects, image)
			part.TextureContent = Content.fromObject(image)
		else
			part.Color = Color3.new(unpack(material.color))
		end
		part.Anchored = true
		part.CFrame = CFrame.new(piece[3], piece[4], piece[5])
		part.Parent = model
	end
	local center, size = model:GetBoundingBox()
	local camera = new("Camera", {FieldOfView = 40}, view)
	camera.CFrame = CFrame.lookAt(center.Position + Vector3.new(1, 0.6, 1).Unit * size.Magnitude * 1.5, center.Position)
	view.CurrentCamera = camera
	model.Parent = view
end

local PageToken = 0

local function show_page()
	PageToken += 1
	local token = PageToken
	clear_page()
	refresh_buttons()
	if not Bundle then
		return
	end
	local tab, rows = CurrentTab, review_rows(CurrentTab)
	local pages = page_count(tab)
	PageLabel.Text = if pages == 0 then "Nothing to review here"
		else tab .. " page " .. CurrentPage .. " of " .. pages .. (if Checked[tab][CurrentPage] then " (checked)" else "")
	for i = (CurrentPage - 1) * PAGE_SIZE + 1, math.min(CurrentPage * PAGE_SIZE, #rows) do
		local info = rows[i]
		local card = new("TextButton", {Text = "", LayoutOrder = i, BackgroundColor3 = FIELD, BorderSizePixel = 0, AutoButtonColor = false}, GridFrame)
		local name = label(string.match(info.name, "[^/]+$") or info.name, 1, card)
		name.Position = UDim2.new(0, 4, 1, -19)
		name.TextSize = 13
		name.TextWrapped = false
		name.TextTruncate = Enum.TextTruncate.AtEnd
		local cross = new("TextLabel", {
			Size = UDim2.fromScale(1, 1), ZIndex = 5, BackgroundColor3 = RED, BackgroundTransparency = 0.25, BorderSizePixel = 0,
			Text = "Left out", TextColor3 = Color3.new(1, 1, 1), Font = Enum.Font.SourceSansBold, TextSize = 18,
			Visible = Blocked[tab][i] == true,
		}, card)
		card.Activated:Connect(function()
			Blocked[tab][i] = not Blocked[tab][i]
			cross.Visible = Blocked[tab][i]
		end)
		local ok, err = pcall(function()
			if tab == "Textures" then
				local image = make_image(info)
				table.insert(PageObjects, image)
				new("ImageLabel", {
					Size = UDim2.new(1, 0, 1, -20), BackgroundColor3 = Color3.fromRGB(120, 60, 120), BorderSizePixel = 0,
					ScaleType = Enum.ScaleType.Fit, ImageContent = Content.fromObject(image),
				}, card)
			else
				show_model(card, info)
			end
		end)
		if not ok then
			log("Could not show " .. info.name .. ": " .. tostring(err))
		end
		task.wait()
		if token ~= PageToken then
			return
		end
	end
end

-- upload

local function error_text(err)
	if type(err) == "table" then
		return tostring(err.Code) .. ": " .. tostring(err.Message)
	end
	return tostring(err)
end

local function upload(object, asset_type, name, hash, creator, cache)
	local key = hash .. "_" .. creator.Key
	if cache[key] then
		return cache[key]
	end
	local request = {Name = string.sub(name, -50), Description = "Imported from " .. Bundle.Meta.map}
	if creator.GroupId then
		request.CreatorId = creator.GroupId
		request.CreatorType = Enum.AssetCreatorType.Group
	end
	for attempt = 1, 8 do
		if Cancelled then
			return nil, "cancelled"
		end
		local ok, result = pcall(function()
			return AssetService:CreatePlatformContentAsync(object, asset_type, request)
		end)
		if ok then
			cache[key] = result.Uri
			return result.Uri
		end
		local code = if type(result) == "table" then tostring(result.Code) else tostring(result)
		if string.find(code, "RateLimited") then
			local delay = tonumber(type(result) == "table" and result.RetryAfter) or 20
			StatusLabel.Text = "Roblox asked to slow down, waiting " .. math.ceil(delay) .. " s"
			task.wait(delay + math.random())
		elseif string.find(code, "UploadFailed") and attempt < 4 then
			task.wait(2 ^ attempt)
		else
			return nil, error_text(result)
		end
	end
	return nil, "gave up after 8 tries"
end

local function run_workers(count, total, work)
	local next_index, running, failure = 1, 0, nil
	for _ = 1, math.min(count, total) do
		running += 1
		task.spawn(function()
			while next_index <= total and not Cancelled and not failure do
				local index = next_index
				next_index += 1
				local ok, err = pcall(work, index)
				if not ok then
					failure = err
				end
			end
			running -= 1
		end)
	end
	while running > 0 do
		task.wait(0.1)
	end
	if failure then
		error(failure, 0)
	end
end

-- building

local HIT_MODES = {
	none = Enum.CollisionFidelity.Box, box = Enum.CollisionFidelity.Box,
	hull = Enum.CollisionFidelity.Hull, precise = Enum.CollisionFidelity.PreciseConvexDecomposition,
}

local function set_static(part)
	part.Anchored = true
	part.CanTouch = false
	part.Material = Enum.Material.SmoothPlastic
	part.TopSurface = Enum.SurfaceType.Smooth
	part.BottomSurface = Enum.SurfaceType.Smooth
end

local function check_cancel()
	if Cancelled then
		error("Cancelled", 0)
	end
end

local function find_sun(direction)
	if Vector3.new(unpack(direction)).Y < 0.05 then
		return
	end
	local target = Vector3.new(unpack(direction))
	local best, best_time, best_latitude = -2, Lighting.ClockTime, Lighting.GeographicLatitude
	for latitude = -80, 80, 5 do
		Lighting.GeographicLatitude = latitude
		for clock = 6, 18, 0.25 do
			Lighting.ClockTime = clock
			local score = Lighting:GetSunDirection():Dot(target)
			if score > best then
				best, best_time, best_latitude = score, clock, latitude
			end
		end
	end
	Lighting.ClockTime = best_time
	Lighting.GeographicLatitude = best_latitude
end

local LIGHTING_PROPS = {
	"ClockTime", "GeographicLatitude", "Brightness", "Ambient", "OutdoorAmbient", "GlobalShadows",
	"FogColor", "FogStart", "FogEnd", "EnvironmentDiffuseScale", "EnvironmentSpecularScale",
	"ExposureCompensation", "LightingStyle",
}

local function apply_lighting(meta)
	local before = {}
	for _, name in LIGHTING_PROPS do
		before[name] = Lighting[name]
	end
	local moved = {}
	for _, child in Lighting:GetChildren() do
		if child:IsA("Atmosphere") and meta.fog or child:IsA("Sky") and meta.sky then
			moved[child] = true
		end
	end
	if meta.sun then
		local sun = meta.sun
		local fill = Vector3.new(unpack(sun.ambient))
		local gray = (fill.X + fill.Y + fill.Z) / 3
		-- Source tone maps its strong blue fill away, so most of the tint goes
		fill = Vector3.one * gray + (fill - Vector3.one * gray) * 0.25
		fill = fill / math.max(gray, 0.01) * math.clamp(gray, 0.05, 0.75) * math.clamp(sun.fill / 410, 0.3, 0.85)
		find_sun(sun.dir)
		-- night maps use a dark or black sun
		local strength = sun.power * math.max(unpack(sun.color))
		Lighting.Brightness = math.clamp(strength / 165, 0, 4)
		Lighting.ExposureCompensation = math.clamp((strength - 300) / 1300, 0, 0.3)
		Lighting.OutdoorAmbient = Color3.new(fill.X, fill.Y, fill.Z)
		Lighting.Ambient = Color3.new(fill.X * 0.53, fill.Y * 0.53, fill.Z * 0.53)
		Lighting.GlobalShadows = true
		Lighting.EnvironmentDiffuseScale = 0.6
		Lighting.EnvironmentSpecularScale = 0.4
		pcall(function()
			Lighting.LightingStyle = Enum.LightingStyle.Realistic
		end)
	end
	if meta.fog then
		Lighting.FogColor = Color3.new(unpack(meta.fog.color))
		Lighting.FogStart = meta.fog.start
		Lighting.FogEnd = meta.fog["end"]
	end
	return before, moved
end

local function build(preview, creator)
	local meta = Bundle.Meta
	local cache = plugin:GetSetting(CACHE_KEY) or {}
	local texture_content, mesh_content, objects = {}, {}, {}

	local mesh_used, texture_used = {}, {}
	local function use(mesh, material)
		mesh_used[mesh] = true
		local texture = meta.materials[material + 1].texture
		local normal = meta.materials[material + 1].normal
		if texture and not Blocked.Textures[texture + 1] then
			texture_used[texture] = true
			if normal and not Blocked.Textures[normal + 1] then
				texture_used[normal] = true
			end
		end
	end
	local sky = Options.Lights and not preview and meta.sky or nil
	for _, texture in sky or {} do
		if Blocked.Textures[texture + 1] then
			sky = nil
			break
		end
		texture_used[texture] = true
	end
	for _, item in meta.world do
		use(item.mesh, item.mat)
	end
	for _, row in meta.parts do
		for _, face in row[8] do
			local material = meta.materials[face[2] + 1]
			local picture = if face[8] == 1 then material.flip else material.texture
			local normal = if face[8] == 1 then material.normal_flip else material.normal
			if not Blocked.Textures[picture + 1] then
				texture_used[picture] = true
				if normal and not Blocked.Textures[normal + 1] then
					texture_used[normal] = true
				end
			end
		end
	end
	for _, prop in meta.props do
		if not Blocked.Models[prop.model + 1] then
			for _, piece in meta.models[prop.model + 1].parts do
				use(piece[1], piece[2])
			end
		end
	end

	local function load_all(used, rows, asset_type, make, target, title)
		local list = {}
		for index in used do
			table.insert(list, index)
		end
		table.sort(list)
		local done = 0
		run_workers(if preview then 1 else UPLOAD_WORKERS, #list, function(at)
			local index = list[at]
			local info = rows[index + 1]
			local hash = meta.blobs[info.blob + 1][5]
			local known = not preview and cache[hash .. "_" .. creator.Key]
			if known then
				target[index] = Content.fromUri(known)
			else
				local object = make(info)
				if preview then
					table.insert(objects, object)
					target[index] = Content.fromObject(object)
				else
					local uri, reason = upload(object, asset_type, info.name, hash, creator, cache)
					object:Destroy()
					if uri then
						target[index] = Content.fromUri(uri)
					elseif reason ~= "cancelled" then
						log("Not uploaded: " .. info.name .. " (" .. tostring(reason) .. ")")
						if string.find(tostring(reason), "NotAllowed") or string.find(tostring(reason), "UnsupportedContext") then
							error("Studio refused the upload. " .. tostring(reason), 0)
						end
					end
				end
			end
			done += 1
			progress(title, done, #list)
			if done % 10 == 0 then
				if not preview then
					plugin:SetSetting(CACHE_KEY, cache)
				end
				task.wait()
			end
		end)
		if not preview then
			plugin:SetSetting(CACHE_KEY, cache)
		end
		check_cancel()
	end
	load_all(texture_used, meta.textures, Enum.AssetType.Image, make_image, texture_content, "Textures")
	load_all(mesh_used, meta.meshes, Enum.AssetType.Mesh, make_mesh, mesh_content, "Meshes")

	local map = Instance.new("Model")
	map.Name = meta.map .. (if preview then " (preview)" else "")
	map.Archivable = not preview
	local folders = {}
	local function folder(name)
		if not folders[name] then
			folders[name] = new("Folder", {Name = name}, map)
		end
		return folders[name]
	end
	local entity_models = {}
	local function entity_model(index)
		local info = meta.entities[tostring(index)]
		if not entity_models[index] then
			local model = new("Model", {Name = info.name}, folder("Entities"))
			model:SetAttribute("Class", info.class)
			model.WorldPivot = CFrame.new(unpack(info.pivot))
			entity_models[index] = model
		end
		return entity_models[index]
	end

	local surface_cache = {}
	local function dress(part, material_index)
		local material = meta.materials[material_index + 1]
		local content = material.texture and texture_content[material.texture]
		part.DoubleSided = material.double
		part.Transparency = 1 - material.opacity
		part:SetAttribute("NoShadow", material.opacity < 1 or nil)
		if not content then
			part.Color = if material.color then Color3.new(unpack(material.color)) else Color3.fromRGB(150, 150, 150)
		elseif material.mode == "alpha" or material.normal and texture_content[material.normal] then
			if not surface_cache[material_index] then
				local normal = material.normal and texture_content[material.normal] or nil
				local surface
				if preview then
					surface = AssetService:CreateSurfaceAppearanceAsync({ColorMap = content, NormalMap = normal})
				else -- that function refuses uploaded images
					surface = Instance.new("SurfaceAppearance")
					surface.ColorMapContent = content
					if normal then
						surface.NormalMapContent = normal
					end
				end
				surface.AlphaMode = if material.mode == "alpha" then Enum.AlphaMode.Transparency else Enum.AlphaMode.Overlay
				surface_cache[material_index] = surface
			end
			surface_cache[material_index]:Clone().Parent = part
		else
			part.TextureContent = content
		end
	end

	local templates = {}
	local function template(mesh, material, hit)
		local key = mesh .. "_" .. material .. "_" .. hit
		if templates[key] == nil then
			local content = mesh_content[mesh]
			local made = false
			for attempt = 1, if preview then 1 else 6 do
				if not content then
					break
				end
				local ok, result = pcall(function()
					return AssetService:CreateMeshPartAsync(content, {CollisionFidelity = HIT_MODES[hit]})
				end)
				if ok then
					made = result
					set_static(made)
					made.Name = meta.meshes[mesh + 1].name
					made.CanCollide = hit ~= "none"
					made.CanQuery = hit ~= "none"
					dress(made, material)
					break
				end
				if attempt == 6 or preview then
					log("Mesh failed: " .. meta.meshes[mesh + 1].name .. " (" .. error_text(result) .. ")")
				else
					task.wait(attempt * 2)
				end
			end
			templates[key] = made
		end
		return templates[key]
	end

	local pictures = {}
	local function picture_for(face)
		local key = face[2] .. "_" .. face[8]
		if pictures[key] == nil then
			local material = meta.materials[face[2] + 1]
			local content = texture_content[if face[8] == 1 then material.flip else material.texture]
			local normal = if face[8] == 1 then material.normal_flip else material.normal
			local texture = false
			if content then
				texture = Instance.new("Texture")
				texture.Name = string.match(material.name, "[^/]+$") or material.name
				texture.ColorMapContent = content
				texture.Transparency = 1 - material.opacity
				if normal and texture_content[normal] then
					texture.NormalMapContent = texture_content[normal]
				end
			end
			pictures[key] = texture
		end
		return pictures[key]
	end

	for i, row in meta.parts do
		local part = Instance.new(if row[1] == 1 then "WedgePart" else "Part")
		set_static(part)
		local material = meta.materials[row[6] + 1]
		part.Name = if material then string.match(material.name, "[^/]+$") or material.name else "Part"
		part.Size = Vector3.new(unpack(row[5]))
		part.CFrame = CFrame.new(row[3][1], row[3][2], row[3][3], unpack(row[4]))
		if material and material.color then
			part.Color = Color3.new(unpack(material.color))
		end
		if row[7] == 1 then
			part.Transparency = 1
		end
		for _, face in row[8] do
			local source = picture_for(face)
			if source then
				local texture = source:Clone()
				texture.Face = Enum.NormalId[face[1]]
				texture.StudsPerTileU = face[3]
				texture.StudsPerTileV = face[4]
				texture.OffsetStudsU = face[5]
				texture.OffsetStudsV = face[6]
				texture.Rotation = face[7]
				texture.Parent = part
			end
		end
		part.Parent = if row[2] ~= 0 then entity_model(row[2]) else folder("Parts")
		if i % 500 == 0 then
			progress("Building parts", i, #meta.parts)
			check_cancel()
			task.wait()
		end
	end

	for i, item in meta.world do
		local source = template(item.mesh, item.mat, "none")
		if source then
			local part = source:Clone()
			part.Position = Vector3.new(unpack(item.pos))
			part.Locked = item["in"] == "sky"
			part.CastShadow = item["in"] ~= "sky" and not part:GetAttribute("NoShadow")
			part.Parent = if item.ent ~= 0 then entity_model(item.ent) else folder(if item["in"] == "sky" then "Skybox" else "World")
		end
		if i % 20 == 0 then
			progress("Placing surfaces", i, #meta.world)
			check_cancel()
			task.wait()
		end
	end

	for i, prop in meta.props do
		if not Blocked.Models[prop.model + 1] then
			local info = meta.models[prop.model + 1]
			local base = CFrame.new(prop.pos[1], prop.pos[2], prop.pos[3], unpack(prop.rot))
			local holder = folder(if prop["in"] == "sky" then "Skybox" else "Props")
			if #info.parts > 1 then
				holder = new("Model", {Name = string.match(info.name, "([^/]+)%.mdl$") or info.name, WorldPivot = base}, holder)
			end
			for _, piece in info.parts do
				local source = template(piece[1], piece[2], prop.hit)
				if source then
					local part = source:Clone()
					part.Size *= prop.scale
					part.Locked = prop["in"] == "sky"
					part.CastShadow = prop["in"] ~= "sky" and not part:GetAttribute("NoShadow")
					part.CFrame = base * CFrame.new(Vector3.new(piece[3], piece[4], piece[5]) * prop.scale)
					part.Parent = holder
				end
			end
		end
		if i % 50 == 0 then
			progress("Placing props", i, #meta.props)
			check_cancel()
			task.wait()
		end
	end

	if Options.Collision and meta.shape_count > 0 then
		local data = read_blob(meta.shapes)
		for i = 0, meta.shape_count - 1 do
			local v = table.create(18)
			for k = 0, 17 do
				v[k + 1] = buffer.readf32(data, i * 72 + k * 4)
			end
			local part = Instance.new(if v[1] == 1 then "WedgePart" else "Part")
			set_static(part)
			part.Name = "Collider"
			part.Transparency = 1
			part.CastShadow = false
			part.CanQuery = v[2] == 0
			part.Locked = true
			part.Size = Vector3.new(v[16], v[17], v[18])
			part.CFrame = CFrame.new(v[4], v[5], v[6], v[7], v[8], v[9], v[10], v[11], v[12], v[13], v[14], v[15])
			part.Parent = if v[3] ~= 0 then entity_model(v[3]) else folder(if v[2] == 1 then "Clips" else "Collision")
			if i % 1000 == 999 then
				progress("Collision", i + 1, meta.shape_count)
				check_cancel()
				task.wait()
			end
		end
	end

	if Options.Lights then
		for _, light in meta.lights do
			local part = new("Part", {
				Name = "Light", Size = Vector3.one * 0.2, Transparency = 1, Anchored = true, CanCollide = false,
				CanQuery = false, CanTouch = false, CastShadow = false, Position = Vector3.new(unpack(light.pos)),
			}, folder("Lights"))
			local lamp = new(if light.dir then "SpotLight" else "PointLight", {
				Color = Color3.new(unpack(light.color)), Range = light.range, Brightness = light.power, Shadows = false,
			}, part)
			if light.dir then
				local aim = Vector3.new(unpack(light.dir))
				local up = if math.abs(aim.Y) > 0.99 then Vector3.xAxis else Vector3.yAxis
				part.CFrame = CFrame.lookAlong(part.Position, aim, up)
				lamp.Face = Enum.NormalId.Front
				lamp.Angle = light.angle
			end
		end
	end

	if Options.Spawns then
		for _, spawn in meta.spawns do
			new("SpawnLocation", {
				Size = Vector3.new(4, 1, 4), Transparency = 1, Anchored = true, CanCollide = false, CanQuery = false,
				CFrame = CFrame.new(spawn[1], spawn[2] + 0.5, spawn[3]) * CFrame.Angles(0, math.rad(spawn[4] - 90), 0),
				Duration = 0, Neutral = true,
			}, folder("Spawns"))
		end
	end

	check_cancel()
	for _, child in map:GetChildren() do
		child.Parent = nil
	end
	map.Parent = workspace
	for _, holder in folders do
		local children = holder:GetChildren()
		if #children > 1000 then
			for _, child in children do
				child.Parent = nil
			end
			holder.Parent = map
			for i, child in children do
				child.Parent = holder
				if i % 1000 == 0 then
					progress("Adding " .. holder.Name, i, #children)
					task.wait()
				end
			end
		else
			holder.Parent = map
			task.wait()
		end
	end

	if Options.Water and not preview then
		for _, water in meta.water do
			workspace.Terrain:FillBlock(CFrame.new(water[1], water[2], water[3]), Vector3.new(water[4], water[5], water[6]), Enum.Material.Water)
		end
	end
	local before, moved = {}, {}
	if Options.Lights then
		before, moved = apply_lighting(meta)
		for child in moved do
			if child:IsA("Atmosphere") or sky then
				child.Parent = nil
			end
		end
		if sky then
			local object = new("Sky", {Name = meta.map .. " sky", CelestialBodiesShown = false}, nil)
			for side, texture in sky do
				if texture_content[texture] then
					object["Skybox" .. side] = texture_content[texture].Uri
				end
			end
			object.Parent = Lighting
		end
		if meta.grading then
			new("ColorCorrectionEffect", {
				Name = meta.map .. " grading", Contrast = meta.grading.contrast, Brightness = meta.grading.brightness,
				Saturation = meta.grading.saturation, TintColor = Color3.new(unpack(meta.grading.tint)), Archivable = not preview,
			}, Lighting)
		end
	end
	if preview then
		map.Destroying:Once(function()
			local grading = Lighting:FindFirstChild(meta.map .. " grading")
			if grading then
				grading:Destroy()
			end
			for name, value in before do
				Lighting[name] = value
			end
			for child in moved do
				child.Parent = Lighting
			end
			for _, object in objects do
				object:Destroy()
			end
		end)
	end
	Selection:Set({map})
	return map
end

local PreviewMap = nil

local function start(preview)
	if Busy or not Bundle then
		return
	end
	if not preview and review_left() > 0 then
		log("Check every review page before uploading.")
		return
	end
	local creator = {Key = "user"}
	local group = tonumber(GroupBox.Text)
	if group then
		creator = {Key = "group" .. group, GroupId = group}
	end
	Busy, Cancelled = true, false
	ErrorLabel.Visible = false
	if PreviewMap then
		PreviewMap:Destroy()
		PreviewMap = nil
	end
	PageToken += 1
	clear_page()
	refresh_buttons()
	local recording = ChangeHistoryService:TryBeginRecording("Source2RBX import", "Import Source map")
	local began = os.clock()
	local ok, result = pcall(build, preview, creator)
	if recording then
		ChangeHistoryService:FinishRecording(recording, if ok then Enum.FinishRecordingOperation.Commit else Enum.FinishRecordingOperation.Cancel)
	end
	Busy = false
	if ok then
		PreviewMap = if preview then result else nil
		log("Done in " .. math.ceil(os.clock() - began) .. " s: " .. result.Name)
	else
		local reason = error_text(result)
		if string.find(reason, "Allow Local Plugins To Create Assets") then
			reason = "Turn on \"Allow Local Plugins To Create Assets\" in Studio Settings, then try again."
		end
		log("Stopped: " .. reason)
		warn("Source2RBX stopped: " .. reason)
		ErrorLabel.Text = "Import stopped. " .. reason
		ErrorLabel.Visible = true
		Root.CanvasPosition = Vector2.zero
	end
	show_page()
end

-- buttons

OpenButton.Activated:Connect(function()
	local files = StudioService:PromptImportFilesAsync({"s2r"})
	if not files then
		log("Studio refused the file. Files over 100 MB do not open.")
		return
	end
	if #files == 0 then
		return
	end
	local ok, result = pcall(open_files, files)
	if not ok then
		log("Could not open: " .. tostring(result))
		return
	end
	Bundle = result
	Blocked = {Textures = {}, Models = {}}
	Checked = {Textures = {}, Models = {}}
	CurrentTab, CurrentPage = "Textures", 1
	local meta = Bundle.Meta
	InfoLabel.Text = meta.map .. ": " .. #meta.textures .. " textures, " .. #meta.parts .. " parts, " .. #meta.meshes .. " meshes, "
		.. #meta.props .. " props, " .. meta.shape_count .. " invisible collision parts"
	show_page()
end)

local function set_tab(tab)
	CurrentTab, CurrentPage = tab, 1
	show_page()
end

TexturesTab.Activated:Connect(function()
	set_tab("Textures")
end)

ModelsTab.Activated:Connect(function()
	set_tab("Models")
end)

BackButton.Activated:Connect(function()
	CurrentPage = math.max(1, CurrentPage - 1)
	show_page()
end)

CheckButton.Activated:Connect(function()
	Checked[CurrentTab][CurrentPage] = true
	if CurrentPage < page_count(CurrentTab) then
		CurrentPage += 1
	elseif CurrentTab == "Textures" and #Bundle.Meta.models > 0 then
		CurrentTab, CurrentPage = "Models", 1
	end
	show_page()
end)

for order, name in {"Collision", "Water", "Lights", "Spawns"} do
	local toggle = button(name, order, OptionRow, GREEN)
	toggle.Activated:Connect(function()
		Options[name] = not Options[name]
		toggle.BackgroundColor3 = if Options[name] then GREEN else FIELD
	end)
end

PreviewButton.Activated:Connect(function()
	start(true)
end)

ImportButton.Activated:Connect(function()
	start(false)
end)

CancelButton.Activated:Connect(function()
	Cancelled = true
end)

ToolbarButton.Click:Connect(function()
	Widget.Enabled = not Widget.Enabled
end)

Widget:GetPropertyChangedSignal("Enabled"):Connect(function()
	ToolbarButton:SetActive(Widget.Enabled)
end)

plugin.Unloading:Connect(function()
	Cancelled = true
	if PreviewMap then
		PreviewMap:Destroy()
	end
	clear_page()
end)

refresh_buttons()
