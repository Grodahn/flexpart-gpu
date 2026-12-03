program era5_reader_oracle
  ! Link to the same unmodified reader entry points as the #211 oracle.
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, &
    nuvzmax, nwzmax, nxfield, ny, nlev_ec, nuvz, nwz, xlon0, ylat0, dx, dy, &
    ps, u10, v10, tt2, td2, oro, akm, bkm, akz, bkz, lsprec, convprec
  implicit none
  integer, parameter :: memory_slot = 1, file_index = 1
  integer :: output_unit
  character(len=1024) :: input_dir, input_name, output_path
  real(kind=4), allocatable :: uuh(:,:,:), vvh(:,:,:), wwh(:,:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, input_name)
  call get_command_argument(3, output_path)
  if (len_trim(input_dir) == 0 .or. len_trim(input_name) == 0 .or. len_trim(output_path) == 0) &
    error stop 'usage: era5_reader_oracle <input-dir/> <input-name> <output>'
  if (numpf /= 1) error stop 'Expected the pinned single-member build'

  ideltas=1
  nxshift=0
  numbnests=0
  nxmaxn=0
  nymaxn=0
  path(3)=trim(input_dir)
  length(3)=len_trim(input_dir)
  allocate(wfname(1))
  wfname(file_index)=trim(input_name)

  call gridcheck_ecmwf
  if (nxfield /= 65 .or. ny /= 41 .or. nxmax /= 65 .or. nymax /= 41 .or. &
      nlev_ec /= 137 .or. nwz /= 138 .or. nuvz /= 138 .or. lprecint) &
    error stop 'Unexpected L137 reader grid or precipitation layout'
  allocate(uuh(0:nxmax-1,0:nymax-1,nuvzmax), vvh(0:nxmax-1,0:nymax-1,nuvzmax))
  allocate(wwh(0:nxmax-1,0:nymax-1,nwzmax))
  call readwind_ecmwf(file_index, memory_slot, uuh, vvh, wwh)

  ! The stream preserves every real32 value in south-to-north reader order.
  open(newunit=output_unit, file=trim(output_path), status='new', access='stream', form='unformatted')
  write(output_unit) xlon0, ylat0, dx, dy
  write(output_unit) akm(1:nwz), bkm(1:nwz), akz(1:nuvz), bkz(1:nuvz)
  write(output_unit) wwh(:,:,1:nwz), ps(:,:,1,memory_slot), oro, &
    u10(:,:,1,memory_slot), v10(:,:,1,memory_slot), tt2(:,:,1,memory_slot), td2(:,:,1,memory_slot), &
    lsprec(:,:,1,1,memory_slot), convprec(:,:,1,1,memory_slot)
  close(output_unit)
end program era5_reader_oracle
